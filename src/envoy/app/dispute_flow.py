import asyncio
import base64
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from typing import Protocol
from uuid import UUID

import structlog

from envoy.app.deposit_flow import DepositFlow
from envoy.app.dispute_ports import DisputeCase, DisputeRepository, Outcome, PeerExpectation
from envoy.crypto.keys import PublicKey
from envoy.domain.ids import SessionId
from envoy.domain.telegram import CallbackUpdate, InlineButton, MessageUpdate, ReplyMarkup
from envoy.journal.bundle import (
    BundleReport,
    InvalidBundle,
    decode_bundle,
    join_parts,
    verify_bundle,
)
from envoy.locale import tr
from envoy.ports.clock import Clock
from envoy.ports.rng import Rng
from envoy.telegram.ports import CallbackAnswerer, MessageSender, SendRejected

logger = structlog.get_logger()

ARBITER_PREFIX = "arb:"
CLAIM_COMMAND = "claim_"
ARBITER_TIMEOUT = timedelta(days=7)
CLAIM_WINDOW = timedelta(days=30)
CHOICES: dict[str, Outcome] = {
    "o": "favor_owner",
    "c": "favor_counterpart",
    "b": "refund_both",
}
UNKNOWN_CLAIM = tr("dispute.invalid_claim")
CLAIM_REPLIES = {
    "sent": tr("dispute.gift_sent"),
    "skipped": tr("dispute.gift_unavailable"),
    "failed": tr("dispute.gift_failed"),
}
CLAIM_PENDING = tr("dispute.gift_pending")

type VerdictListener = Callable[[DisputeCase], Awaitable[None]]


class Arbiter(Protocol):
    @property
    def user_id(self) -> int | None: ...
    async def submit(self, case: DisputeCase) -> None: ...


def _summary(report: BundleReport) -> str:
    if report.verified:
        return tr("dispute.report_verified", disclosed=report.disclosed, withheld=report.withheld)
    problems = list(report.problems)
    if not report.chain_ok:
        problems.append("broken_chain")
    if not report.signatures_ok:
        problems.append("bad_signature")
    return tr("dispute.report_unverified") + ", ".join(problems)


class AdminArbiter:
    def __init__(self, sender: MessageSender, admin_user_id: int | None) -> None:
        self._sender = sender
        self._admin = admin_user_id

    @property
    def user_id(self) -> int | None:
        return self._admin

    async def submit(self, case: DisputeCase) -> None:
        if self._admin is None:
            logger.warning("dispute_without_arbiter", sid=str(case.sid))
            return
        who = tr("dispute.opened_by_owner") if case.opened_by_me else tr("dispute.opened_by_peer")
        peer = (
            tr("dispute.missing_report") if case.peer_report is None else _summary(case.peer_report)
        )
        text = "\n".join(
            [
                tr("dispute.heading", hex=case.sid.hex, who=who),
                tr("dispute.terms", terms=case.terms),
                tr("dispute.owner_journal", report=_summary(case.own_report)),
                tr("dispute.peer_journal", peer=peer),
                tr("dispute.deadline", deadline=case.deadline),
                tr("dispute.deposit_scope"),
            ]
        )
        data = f"{ARBITER_PREFIX}{{}}:{case.sid.hex}"
        markup = ReplyMarkup(
            (
                (InlineButton(tr("dispute.favor_owner"), data.format("o"), "success"),),
                (InlineButton(tr("dispute.favor_peer"), data.format("c"), "danger"),),
                (InlineButton(tr("dispute.refund"), data.format("b")),),
            ),
            rich=True,
        )
        try:
            await self._sender.send_message(self._admin, text, reply_markup=markup)
        except SendRejected:
            logger.warning("arbiter_card_failed", sid=str(case.sid))


def claim_hash(token: str) -> bytes:
    return sha256(token.encode("utf-8")).digest()


class DisputeFlow:
    def __init__(
        self,
        repo: DisputeRepository,
        arbiter: Arbiter,
        deposits: DepositFlow | None,
        clock: Clock,
        rng: Rng,
        *,
        timeout: timedelta = ARBITER_TIMEOUT,
        sender: MessageSender | None = None,
        answerer: CallbackAnswerer | None = None,
    ) -> None:
        self._repo = repo
        self._arbiter = arbiter
        self._deposits = deposits
        self._clock = clock
        self._rng = rng
        self._timeout = timeout
        self._sender = sender
        self._answerer = answerer
        self._listeners: dict[int, VerdictListener] = {}
        self._lock = asyncio.Lock()

    def subscribe(self, bot_id: int, listener: VerdictListener) -> None:
        self._listeners[bot_id] = listener

    async def get(self, sid: SessionId) -> DisputeCase | None:
        return await self._repo.get(sid)

    async def open(
        self,
        sid: SessionId,
        bot_id: int,
        owner_user: int,
        offer_hash: bytes,
        terms: str,
        own_report: BundleReport,
        *,
        opened_by_me: bool,
    ) -> DisputeCase:
        async with self._lock:
            existing = await self._repo.get(sid)
            if existing is not None:
                return existing
            now = self._clock.now()
            case = await self._repo.save(
                DisputeCase(
                    sid,
                    bot_id,
                    owner_user,
                    offer_hash,
                    terms,
                    opened_by_me,
                    now,
                    now + self._timeout,
                    own_report,
                )
            )
        if self._deposits is not None:
            await self._deposits.disputed(sid, owner_user, case.deadline)
        await self._arbiter.submit(case)
        return case

    async def expect(self, sid: SessionId, expectation: PeerExpectation) -> None:
        async with self._lock:
            case = await self._repo.get(sid)
            if case is None or case.expected is not None:
                return
            await self._repo.save(replace(case, expected=expectation))

    async def add_part(self, sid: SessionId, index: int, data: bytes) -> None:
        async with self._lock:
            case = await self._repo.get(sid)
            if case is None or case.expected is None or case.peer_report is not None:
                return
            if not 0 <= index < case.expected.total or index in case.parts:
                return
            case = replace(case, parts={**case.parts, index: data})
            if len(case.parts) == case.total:
                case = replace(case, peer_report=self._verify(case))
            case = await self._repo.save(case)
        if case.peer_report is not None and case.outcome is None:
            await self._arbiter.submit(case)

    @staticmethod
    def _verify(case: DisputeCase) -> BundleReport:
        expected = case.expected
        assert expected is not None
        data = join_parts([case.parts[index] for index in range(expected.total)])
        rejected = BundleReport(False, False, None, 0, 0, ("unreadable_bundle",))
        if sha256(data).digest() != expected.bundle_hash:
            return replace(rejected, problems=("bundle_hash_mismatch",))
        try:
            bundle = decode_bundle(data)
        except InvalidBundle:
            return rejected
        report = verify_bundle(
            bundle,
            sid=case.sid,
            author_key=PublicKey.from_bytes(expected.peer_key),
            reader_key=PublicKey.from_bytes(expected.own_key),
            expected_from_author=expected.from_peer,
            expected_from_reader=expected.from_me,
        )
        if report.agreed_offer != case.offer_hash:
            return replace(report, problems=(*report.problems, "different_offer"))
        return report

    async def decide(self, data: str, user_id: int) -> str:
        if not data.startswith(ARBITER_PREFIX):
            return tr("common.unknown_command")
        parts = data.removeprefix(ARBITER_PREFIX).split(":")
        if len(parts) != 2 or parts[0] not in CHOICES:
            return tr("common.unknown_command")
        if self._arbiter.user_id is None or user_id != self._arbiter.user_id:
            return tr("dispute.forbidden")
        try:
            sid = SessionId(UUID(hex=parts[1]))
        except ValueError:
            return tr("common.unknown_command")
        async with self._lock:
            case = await self._repo.get(sid)
            if case is None:
                return tr("dispute.not_found")
            first = case.outcome is None
            if first:
                if self._clock.now() >= case.deadline:
                    return tr("dispute.expired")
                case = replace(case, outcome=CHOICES[parts[0]], decided_by=user_id)
                if case.outcome == "favor_counterpart":
                    token = base64.urlsafe_b64encode(self._rng.token_bytes(24)).decode("ascii")
                    case = replace(
                        case,
                        claim_token=token,
                        claim_hash=claim_hash(token),
                        claim_deadline=self._clock.now() + CLAIM_WINDOW,
                    )
                case = await self._repo.save(case)
        await self._enforce(case)
        return tr("dispute.decided") if first else tr("dispute.already_decided")

    async def _enforce(self, case: DisputeCase) -> None:
        if self._deposits is not None:
            await self._deposits.arbitrated(
                case.sid, case.owner_user, case.outcome == "favor_counterpart"
            )
        listener = self._listeners.get(case.bot_id)
        if listener is not None:
            await listener(case)

    async def claim(self, token: str, user_id: int) -> str:
        async with self._lock:
            case = await self._repo.by_claim(claim_hash(token))
            if (
                case is None
                or case.claim_deadline is None
                or self._clock.now() >= case.claim_deadline
                or user_id == case.owner_user
                or case.claimed_by not in (None, user_id)
                or self._deposits is None
            ):
                return UNKNOWN_CLAIM
            record = await self._deposits.get(case.sid, case.owner_user)
            if record is None:
                return tr("dispute.no_deposit")
            if record.deposit.intent != "forfeit":
                return tr("dispute.claim_unavailable")
            if case.claimed_by is None:
                case = await self._repo.save(replace(case, claimed_by=user_id))
        record = await self._deposits.claim(case.sid, case.owner_user, user_id)
        if record is None:
            return tr("dispute.no_deposit")
        compensation = record.deposit.compensation
        return CLAIM_PENDING if compensation is None else CLAIM_REPLIES.get(compensation, "")

    async def on_callback(self, update: CallbackUpdate) -> bool:
        if not update.data.startswith(ARBITER_PREFIX):
            return False
        reply = await self.decide(update.data, update.user_id)
        if self._answerer is not None:
            await self._answerer.answer_callback(update.callback_id, reply)
        return True

    async def on_message(self, update: MessageUpdate) -> bool:
        words = (update.text or "").split()
        if len(words) != 2 or words[0] != "/start" or not words[1].startswith(CLAIM_COMMAND):
            return False
        if update.is_bot or update.chat_id != update.user_id:
            return False
        reply = await self.claim(words[1].removeprefix(CLAIM_COMMAND), update.user_id)
        if self._sender is not None:
            try:
                await self._sender.send_message(update.chat_id, reply)
            except SendRejected:
                logger.warning("claim_reply_failed")
        return True
