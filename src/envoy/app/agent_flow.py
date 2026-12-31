import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from hashlib import sha256
from re import fullmatch
from types import MappingProxyType
from typing import Any
from uuid import UUID, uuid7

import structlog

from envoy.app.agent_ports import (
    AgentSession,
    DelegationSource,
    Inbound,
    OutboxItem,
    PendingOwner,
    ProtocolRepository,
    StaleSession,
)
from envoy.app.deposit_flow import DepositFlow
from envoy.app.deposit_ports import DepositRecord
from envoy.app.dispute_flow import DisputeFlow
from envoy.app.dispute_ports import DisputeCase, PeerExpectation
from envoy.app.invitations import (
    HUMAN,
    InvitationFlow,
    InvitationRejected,
    VerifiedPeer,
    agent_route,
    sid_of,
)
from envoy.app.journal import SessionJournal
from envoy.app.locks import SessionLocks
from envoy.app.meeting_bookings import MeetingBookings, meeting_interval
from envoy.app.meeting_details import (
    meeting_decision_explanation,
    meeting_starts,
    offer_minutes,
    with_meeting_duration,
)
from envoy.app.personal_calendar import (
    CalendarLinks,
    CalendarUnavailable,
    resolve_calendar_mandate,
    with_calendar,
)
from envoy.app.ports import SessionRepository
from envoy.app.psi_flow import PrivacyNegotiation, PsiVerdict, free_slots, slot_issue
from envoy.app.renderer import TemplateRenderer
from envoy.app.reputation import ReputationBook, agent_counterpart
from envoy.crypto.keys import PublicKey, SigningKey
from envoy.domain.events import (
    ArbiterDecided,
    ChecklistOpened,
    Closed,
    Decided,
    Delivered,
    DepositChanged,
    Disclosed,
    DisputeOpened,
    Escalated,
    IntentParsed,
    MandateAttested,
    Outcome,
    OwnerResolved,
    PeerMessage,
    SessionEvent,
    SessionOpened,
)
from envoy.domain.ids import MandateId, OfferHash, OwnerId, SessionId, owner_for_user
from envoy.domain.intent import Propose
from envoy.domain.meeting import DEFAULT_MEETING_MINUTES
from envoy.domain.offer import IssueValue, Offer
from envoy.domain.session import IllegalTransition, SessionState, SessionView, apply, fold
from envoy.domain.telegram import (
    BotMessageUpdate,
    CallbackUpdate,
    InlineButton,
    MessageUpdate,
    ReplyMarkup,
)
from envoy.engine.engine import Accept, Counter, Decision, NegotiationEngine, Reject
from envoy.execution.checklist import meeting_time, plan_commitments
from envoy.execution.deposit import DepositState
from envoy.execution.deposit_terms import (
    DepositTerms,
    deposit_is_mandatory,
    hold_deadline,
    offered_terms,
)
from envoy.execution.reputation import ReputationKind
from envoy.journal.bundle import BundleReport, encode_bundle, split_parts, verify_bundle
from envoy.locale import tr
from envoy.mandate.commitment import commitment_digest
from envoy.mandate.compiler import CompiledMandate, compile_mandate
from envoy.mandate.ports import MandateStore, StoredMandate
from envoy.mandate.schema import Mandate
from envoy.payments.ports import GIFT_WARNING, Purpose
from envoy.ports.clock import Clock
from envoy.ports.rng import Rng
from envoy.privacy.ports import InvalidPsiMessage
from envoy.protocol.bodies import (
    MAX_PARTS,
    PART_SIZE,
    AcceptBody,
    CapabilitiesBody,
    ClaimBody,
    CommitBody,
    DecisionBody,
    DecisionRequestBody,
    DisputeBody,
    DisputePartBody,
    FulfilledBody,
    OfferBody,
    PsiPurpose,
    PsiRequestBody,
    PsiResponseBody,
    PsiResultBody,
    RejectBody,
    RevokeBody,
    offer_body,
    parse_body,
    version_map,
)
from envoy.protocol.delegation import Delegation, KeyRegistry, delegation_map
from envoy.protocol.envelope import (
    SERVICE_TYPES,
    WIRE_VERSION,
    DecodedEnvelope,
    Envelope,
    InvalidEnvelope,
    MessageType,
    decode_message,
    encode_message,
)
from envoy.protocol.handshake import (
    SUPPORTED_VERSIONS,
    Accepted,
    Capabilities,
    KeyChanged,
    Rejected,
    negotiate,
    verify_hello,
)
from envoy.protocol.limits import ProtocolLimits, RateLimiter, stalled
from envoy.protocol.machine import (
    Cancel,
    DecisionRequested,
    DelegationLost,
    Effect,
    Escalate,
    LocalAccept,
    LocalDispute,
    LocalOffer,
    LocalReady,
    LocalReject,
    LocalRevoke,
    NegotiationState,
    OfferRef,
    OpenChecklist,
    Opened,
    PeerAccept,
    PeerDecision,
    PeerDispute,
    PeerOffer,
    PeerReady,
    PeerReject,
    PeerRevoke,
    Phase,
    PrivacyDone,
    ProtocolEvent,
    Resolved,
    Schedule,
    Send,
    TimerFired,
    transition,
    wins_tie,
)
from envoy.security.authorizer import Action, Allow, AuthContext, Authorizer, Deny, Verdict
from envoy.security.projection import OfferProjection
from envoy.telegram.ports import CallbackAnswerer, MessageSender, SendRejected

logger = structlog.get_logger()
REQUIRED_CAPABILITY = "issue:datetime"
LOCAL_CAPABILITIES = Capabilities.parse(["issue:datetime@1", "issue:place@1"])
RECOVERY_TYPES = frozenset({"decision_request", "decision"})
CALLBACK_PREFIX = "ag:"
DEPOSIT_TITLE = tr("agent.deposit_title")
UNJOURNALED_TYPES = frozenset({"dispute_part"})
MEETING_COUNTER_LIMIT = 5
MEETING_CHOICE_TIMEOUT = 5.0
REPUTATION_OF: dict[str, ReputationKind] = {
    "favor_owner": "breached",
    "refund_both": "disputed",
}
UNEXPECTED_IN_BUNDLE = frozenset({"dispute", "dispute_part", "claim"})
VERDICTS = {
    "favor_owner": tr("agent.verdict_owner"),
    "favor_counterpart": tr("agent.verdict_counterpart"),
    "refund_both": tr("agent.verdict_refund"),
}
AGENT_ALERTS = {
    "revoke_too_late": tr("agent.revoke_late"),
    "decision_overdue": tr("agent.decision_overdue"),
    "revoked_after_commit": tr("agent.revoked_after_commit"),
    "peer_dispute": tr("agent.peer_dispute"),
    "conflicting_decision": tr("agent.conflicting_decision"),
}
DEPOSIT_NOTICE = tr("agent.deposit_notice", gift_warning=GIFT_WARNING)
DEPOSIT_STATUS = {
    DepositState.RESERVED: tr("agent.deposit_reserved"),
    DepositState.PAID: tr("agent.deposit_paid"),
    DepositState.HELD: tr("agent.deposit_held"),
    DepositState.REFUNDED: tr("agent.deposit_refunded"),
    DepositState.FORFEITED: tr("agent.deposit_forfeited"),
    DepositState.VOID: tr("agent.deposit_void"),
}
TERMINAL_OUTCOMES = {
    "rejected": Outcome.rejected,
    "aborted": Outcome.rejected,
    "revoked": Outcome.rejected,
    "expired": Outcome.expired,
}

type EngineFactory = Callable[[CompiledMandate], NegotiationEngine]
type MeetingOfferChoice = Callable[[Mapping[str, object]], Awaitable[int | None]]


@dataclass
class Step:
    session: AgentSession
    stored: StoredMandate
    compiled: CompiledMandate
    events: list[SessionEvent]
    now: datetime
    view: SessionView = field(default_factory=SessionView)
    sends: list[str] = field(default_factory=list)
    acks: list[str] = field(default_factory=list)
    notices: list[tuple[str, ReplyMarkup | None]] = field(default_factory=list)
    recovery: bool = False
    expectation: PeerExpectation | None = None

    def __post_init__(self) -> None:
        self.view = fold(self.events)


class AgentFlow:
    def __init__(
        self,
        repo: ProtocolRepository,
        registry: KeyRegistry,
        delegations: DelegationSource,
        mandates: MandateStore,
        journal: SessionJournal,
        sender: MessageSender,
        authorizer: Authorizer,
        engines: EngineFactory,
        clock: Clock,
        rng: Rng,
        agent_key: SigningKey,
        bot_id: int,
        owner_user_id: int,
        *,
        human_sessions: SessionRepository | None = None,
        answerer: CallbackAnswerer | None = None,
        invitations: InvitationFlow | None = None,
        limits: ProtocolLimits | None = None,
        new_session_id: Callable[[], UUID] = uuid7,
        privacy: PrivacyNegotiation | None = None,
        deposits: DepositFlow | None = None,
        payment_provider: str = "disabled",
        disputes: DisputeFlow | None = None,
        bot_username: Callable[[], Awaitable[str | None]] | None = None,
        reputation: ReputationBook | None = None,
        calendar_links: CalendarLinks | None = None,
        meeting_bookings: MeetingBookings | None = None,
        choose_meeting_offer: MeetingOfferChoice | None = None,
        renderer: TemplateRenderer | None = None,
    ) -> None:
        self._repo = repo
        self._registry = registry
        self._delegations = delegations
        self._mandates = mandates
        self._journal = journal
        self._sender = sender
        self._authorizer = authorizer
        self._engines = engines
        self._clock = clock
        self._rng = rng
        self._key = agent_key
        self._bot_id = bot_id
        self._owner_user = owner_user_id
        self._owner = owner_for_user(owner_user_id)
        self._human_sessions = human_sessions
        self._answerer = answerer
        self._invitations = invitations
        self._limits = limits or ProtocolLimits()
        self._limiter = RateLimiter(self._limits)
        self._new_id = new_session_id
        self._privacy = privacy
        self._deposits = deposits
        self._payment_provider = payment_provider
        self._disputes = disputes
        self._bot_username = bot_username
        self._reputation = reputation
        self._calendar_links = calendar_links
        self._meeting_bookings = meeting_bookings
        self._choose_meeting_offer = choose_meeting_offer
        self._renderer = renderer if renderer is not None else TemplateRenderer("UTC")
        self._locks = SessionLocks()
        self._compiled: dict[MandateId, CompiledMandate] = {}
        self._key_alerts: set[tuple[int, bytes]] = set()

    @property
    def bot_id(self) -> int:
        return self._bot_id

    def _compile(self, stored: StoredMandate, mandate: Mandate | None = None) -> CompiledMandate:
        if mandate is not None and mandate is not stored.mandate:
            return compile_mandate(mandate)
        compiled = self._compiled.get(stored.id)
        if compiled is None:
            compiled = self._compiled[stored.id] = compile_mandate(stored.mandate)
        return compiled

    @staticmethod
    def _meeting_mandate(stored: StoredMandate, view: SessionView) -> Mandate:
        if stored.mandate.template == "meeting" and view.duration_minutes is not None:
            return with_meeting_duration(stored.mandate, view.duration_minutes)
        return stored.mandate

    async def _delegation(self, now: datetime) -> tuple[Delegation, StoredMandate] | None:
        delegation = await self._delegations.current(self._owner)
        stored = await self._mandates.active(self._owner)
        if delegation is None or stored is None or now >= delegation.expires_at:
            return None
        if (delegation.mandate_id, delegation.version) != (stored.id, stored.version):
            return None
        if delegation.agent_key != self._key.public().to_bytes():
            return None
        if delegation.bot_id != self._bot_id:
            return None
        return delegation, stored

    def _handshake_deadline(self, session: AgentSession) -> datetime:
        return min(session.deadline, session.created_at + self._limits.reply_wait)

    async def _pair_full(self, peer_bot_id: int, now: datetime) -> bool:
        active = await self._repo.active_with(self._bot_id, peer_bot_id)
        count = sum(
            session.phase is not Phase.HANDSHAKE or now < self._handshake_deadline(session)
            for session in active
        )
        return count >= self._limits.sessions_per_pair

    def _advertised(self, compiled: CompiledMandate) -> Capabilities:
        extra = () if self._privacy is None else self._privacy.capabilities(compiled)
        terms = self._offered(compiled)
        deposit = () if terms is None else terms.capabilities()
        return Capabilities.parse([*LOCAL_CAPABILITIES.items(), *extra, *deposit])

    def _offered(self, compiled: CompiledMandate) -> DepositTerms | None:
        if self._deposits is None:
            return None
        return offered_terms(
            compiled.deposit,
            compiled.template,
            self._payment_provider,
            self._deposits.provider.capabilities(),
        )

    def _terms(self, step: Step) -> DepositTerms | None:
        terms = self._offered(step.compiled)
        if terms is None or not terms.agreed(step.session.capabilities):
            return None
        return terms

    def _nonce(self) -> bytes:
        return self._rng.token_bytes(16)

    def _ttl(self) -> timedelta:
        return self._limits.nonce_window

    def _message(
        self,
        session: AgentSession,
        kind: MessageType,
        body: Mapping[str, Any],
        now: datetime,
        *,
        seq: int,
        chain: Mapping[str, Any] | None = None,
    ) -> str:
        ts = int(now.timestamp())
        return encode_message(
            Envelope(
                v=WIRE_VERSION,
                sid=session.id,
                seq=seq,
                ack=session.peer_seq,
                type=kind,
                body=body,
                ts=ts,
                exp=ts + int(self._ttl().total_seconds()),
                nonce=self._nonce(),
                chain=chain,
            ),
            self._key,
        )

    def _enqueue(
        self,
        step: Step,
        kind: MessageType,
        body: Mapping[str, Any],
        *,
        chain: Mapping[str, Any] | None = None,
    ) -> None:
        session = step.session
        recovery = kind in RECOVERY_TYPES
        seq = (session.my_recovery if recovery else session.my_seq) + 1
        text = self._message(session, kind, body, step.now, seq=seq, chain=chain)
        item = OutboxItem(
            seq=seq,
            type=kind,
            text=text,
            deadline=step.now + self._ttl(),
            next_at=step.now + self._limits.retry_interval,
            attempts=1,
            recovery=recovery,
        )
        if recovery:
            session = replace(session, my_recovery=seq)
        else:
            session = replace(session, my_seq=seq)
        kept = tuple(entry for entry in session.outbox if entry.type != kind or not recovery)
        retained = (*kept, item) if kind != "decision" else kept
        step.session = replace(session, outbox=retained)
        step.sends.append(text)
        if kind not in UNJOURNALED_TYPES:
            self._journal_event(step, PeerMessage(direction="out", text=text))

    def _ack(self, step: Step) -> None:
        session = step.session
        step.acks.append(self._message(session, "ack", {}, step.now, seq=max(session.my_seq, 1)))

    def _journal_event(self, step: Step, event: SessionEvent) -> bool:
        try:
            view = apply(step.view, event)
        except IllegalTransition:
            logger.info(
                "agent_journal_event_skipped", sid=str(step.session.id), kind=type(event).__name__
            )
            return False
        step.events.append(event)
        step.view = view
        return True

    async def _load(self, session: AgentSession, now: datetime) -> Step:
        stored = await self._mandates.get(session.mandate_id)
        events = await self._journal.events(session.id)
        step = Step(session, stored, self._compile(stored), events, now)
        step.compiled = self._compile(stored, self._meeting_mandate(stored, step.view))
        return step

    async def _persist(self, step: Step, base: int, inbound: Inbound | None) -> AgentSession:
        if step.session.state.terminal:
            outbox = tuple(item for item in step.session.outbox if not item.recovery)
            step.session = replace(step.session, outbox=outbox)
        commitment = commitment_digest(step.stored.mandate, step.stored.salt)
        for event in step.events[base:]:
            await self._journal.append(step.session.id, event, commitment)
        if self._bundle_due(step.session):
            written = len(step.events)
            report = await self._send_bundle(step)
            for event in step.events[written:]:
                await self._journal.append(step.session.id, event, commitment)
            await self._open_case(step, report)
        saved = await self._repo.save(step.session, inbound=inbound)
        if step.expectation is not None and self._disputes is not None:
            await self._disputes.expect(saved.id, step.expectation)
        if self._meeting_bookings is not None and saved.phase in (Phase.ABORTED, Phase.REVOKED):
            await self._meeting_bookings.release(saved.owner_id, saved.id)
        await self._release_failed_deal(saved)
        await self._transmit(saved, step)
        return saved

    async def _transmit(self, session: AgentSession, step: Step) -> None:
        destination = f"@{session.peer_username}" if session.peer_username else session.peer_bot_id
        for text in [*step.sends, *step.acks]:
            try:
                await self._sender.send_message(destination, text)
            except SendRejected as error:
                logger.warning("agent_send_rejected", sid=str(session.id), reason=str(error))
        for text, markup in step.notices:
            try:
                await self._sender.send_message(session.owner_chat_id, text, reply_markup=markup)
            except SendRejected:
                logger.warning("agent_owner_notice_failed", sid=str(session.id))

    def _authorize(
        self, step: Step, action: Action, approved: frozenset[OfferHash] = frozenset()
    ) -> Verdict:
        ctx = AuthContext(
            view=step.view,
            mandate=step.compiled,
            counterpart_id=step.session.peer_bot_id,
            now=step.now,
            reply_window_open=True,
            approved=approved,
            deposit=self._terms(step),
            provider=None if self._deposits is None else self._deposits.provider.capabilities(),
        )
        return self._authorizer.authorize(action, ctx)

    def _apply(self, step: Step, event: ProtocolEvent) -> None:
        result = transition(step.session.state, event)
        step.session = replace(step.session, state=result.state)
        for effect in result.effects:
            self._effect(step, effect)
        if result.rejected is not None:
            logger.info("protocol_event_ignored", sid=str(step.session.id), reason=result.rejected)
        self._settle(step)

    def _timer_delay(self, step: Step, timer: str) -> timedelta:
        wait = self._limits.reply_wait
        if timer == "ready":
            policy = step.compiled.deposit
            if self._terms(step) is not None and policy is not None:
                return max(step.compiled.escalation.timeout, policy.payment_window + wait)
            return max(wait, step.compiled.escalation.timeout)
        return wait

    def _effect(self, step: Step, effect: Effect) -> None:
        session = step.session
        match effect:
            case Send():
                self._send_effect(step, effect)
            case Schedule(timer=timer):
                due = step.now + self._timer_delay(step, timer)
                step.session = replace(
                    session, timers=MappingProxyType({**session.timers, timer: due})
                )
            case Cancel(timer=timer):
                timers = {key: value for key, value in session.timers.items() if key != timer}
                step.session = replace(session, timers=MappingProxyType(timers))
            case OpenChecklist(hash=hash):
                self._open_checklist(step, hash)
            case Escalate(reason=reason):
                step.notices.append((AGENT_ALERTS.get(reason, tr("agent.attention")), None))

    def _send_effect(self, step: Step, send: Send) -> None:
        session = step.session
        match send.type:
            case "propose" | "counter":
                assert send.hash is not None
                offer = session.offers[send.hash]
                self._enqueue(step, send.type, offer_body(offer, send.round, send.previous))
            case "accept":
                self._enqueue(step, "accept", {"offer_hash": send.hash})
            case "commit":
                self._enqueue(step, "commit", {"stage": "ready", "offer_hash": send.hash})
            case "decision" if step.recovery:
                self._enqueue(
                    step,
                    "decision",
                    {
                        "offer_hash": send.hash,
                        "decision": send.decision,
                        "cursor": session.peer_recovery,
                        "decided_at": int(step.now.timestamp()),
                    },
                )
            case "decision":
                self._enqueue(
                    step,
                    "commit",
                    {"stage": "decision", "offer_hash": send.hash, "decision": send.decision},
                )
            case "decision_request":
                self._enqueue(
                    step,
                    "decision_request",
                    {"offer_hash": send.hash, "cursor": session.peer_recovery},
                )
            case "revoke":
                self._enqueue(step, "revoke", {"offer_hash": send.hash})
            case "reject":
                self._enqueue(step, "reject", {"reason": send.reason or "rejected"})

    def _open_checklist(self, step: Step, hash: OfferHash) -> None:
        offer = step.session.offers.get(hash)
        if offer is None:
            return
        plan = plan_commitments(offer, step.compiled.template)
        items = tuple(commitment.text for commitment in plan)
        if step.view.state is SessionState.AGREED:
            self._journal_event(step, ChecklistOpened(items=items))
        terms = self._renderer.terms(offer.values)
        lines = [
            tr("agent.agreement_confirmed", terms=terms),
            *(f"• {item}" for item in items),
        ]
        explanation = meeting_decision_explanation(step.compiled, offer, accepted=True)
        if explanation:
            lines.append("\n" + tr("renderer.explanation_block", explanation=explanation))
        buttons = []
        data = f"{CALLBACK_PREFIX}{{}}:{step.session.id.hex}:0"
        if step.session.deposit_opened:
            buttons.append(
                (InlineButton(tr("agent.confirm_fulfillment"), data.format("f"), "success"),)
            )
            lines.append(tr("agent.fulfillment_hint"))
        if self._disputes is not None:
            buttons.append((InlineButton(tr("agent.open_dispute"), data.format("x"), "danger"),))
        markup = ReplyMarkup(tuple(buttons), rich=True) if buttons else None
        step.notices.append(("\n".join(lines), markup))

    def _settle(self, step: Step) -> None:
        state = step.session.state
        if not state.terminal or step.session.closed:
            return
        if state.phase in (Phase.EXECUTING, Phase.DISPUTED, Phase.RESOLVED):
            return
        outcome = TERMINAL_OUTCOMES.get(state.outcome or "rejected", Outcome.rejected)
        self._journal_event(step, Closed(outcome=outcome, reason=state.outcome or "closed"))
        step.session = replace(step.session, closed=True, timers=MappingProxyType({}))
        step.notices.append((tr("agent.negotiation_failed"), None))

    def _announce_capabilities(self, step: Step) -> None:
        items = list(self._advertised(step.compiled).items())
        self._enqueue(step, "capabilities", {"items": items})

    async def open(
        self, peer_bot_id: int, owner: OwnerId, *, peer_username: str | None = None
    ) -> SessionId:
        if owner != self._owner:
            raise PermissionError(tr("agent.wrong_owner"))
        now = self._clock.now()
        own = await self._delegation(now)
        if own is None:
            raise PermissionError(tr("agent.delegation_required"))
        delegation, stored = own
        if await self._pair_full(peer_bot_id, now):
            raise PermissionError(tr("agent.session_limit"))
        sid = SessionId(self._new_id())
        session = AgentSession(
            id=sid,
            bot_id=self._bot_id,
            peer_bot_id=peer_bot_id,
            peer_username=peer_username,
            owner_id=self._owner,
            owner_chat_id=self._owner_user,
            mandate_id=stored.id,
            mandate_version=stored.version,
            state=NegotiationState(role="coordinator", me=delegation.agent_id.bytes, peer=b""),
            deadline=now + stored.mandate.limits.session_deadline,
            created_at=now,
        )
        async with self._locks.for_key(sid):
            step = Step(session, stored, self._compile(stored), [], now)
            self._start_handshake(step)
            self._open_journal(step)
            self._enqueue(step, "hello", self._hello(delegation), chain=delegation_map(delegation))
            await self._persist(step, 0, None)
        return sid

    def _start_handshake(self, step: Step) -> None:
        step.session = replace(
            step.session, timers=MappingProxyType({"reply": self._handshake_deadline(step.session)})
        )

    def _open_journal(self, step: Step) -> None:
        session = step.session
        opening: list[SessionEvent] = [
            SessionOpened(
                owner_id=session.owner_id,
                mandate_id=session.mandate_id,
                connection_id=f"agent:{session.peer_bot_id}",
                counterpart_chat_id=session.peer_bot_id,
                owner_chat_id=session.owner_chat_id,
                topic_id=None,
                deadline=session.deadline,
            ),
            MandateAttested(
                mandate_id=session.mandate_id,
                version=session.mandate_version,
                attestation=step.stored.attestation,
            ),
            Disclosed(),
        ]
        for event in opening:
            self._journal_event(step, event)

    @staticmethod
    def _hello(delegation: Delegation, token: str | None = None) -> dict[str, Any]:
        return {
            "agent_id": delegation.agent_id.bytes,
            "owner_id": delegation.owner_id.bytes,
            "min_version": version_map(SUPPORTED_VERSIONS[0]),
            "max_version": version_map(SUPPORTED_VERSIONS[1]),
            "token": token,
        }

    async def receive(self, update: BotMessageUpdate) -> None:
        if update.bot_id != self._bot_id or await self._repo.seen(update.bot_id, update.update_id):
            return
        now = self._clock.now()
        marker = Inbound(update.bot_id, update.update_id, update.from_bot_id)
        if not update.text.startswith("envoy/"):
            await self._repo.mark(marker)
            return
        pair = (self._bot_id, update.from_bot_id)
        try:
            decoded = decode_message(update.text)
        except InvalidEnvelope as error:
            logger.info("protocol_message_invalid", reason=error.reason)
            await self._repo.mark(marker)
            return
        envelope = decoded.envelope
        session_key = (self._bot_id, envelope.sid)
        if not self._limiter.allow(update.from_bot_id, pair, session_key, now):
            logger.info("protocol_rate_limited", sender=update.from_bot_id)
            await self._repo.mark(marker)
            return
        stamp = int(now.timestamp())
        skew = int(self._limits.max_clock_skew.total_seconds())
        if envelope.exp < stamp or envelope.ts > stamp + skew:
            await self._repo.mark(marker)
            return
        if await self._repo.nonce_seen(update.from_bot_id, envelope.nonce, now):
            await self._repo.mark(marker)
            return
        inbound = Inbound(
            update.bot_id,
            update.update_id,
            update.from_bot_id,
            envelope.nonce,
            datetime.fromtimestamp(envelope.exp, now.tzinfo) + self._limits.max_clock_skew,
            update.text,
        )
        async with self._locks.for_key(envelope.sid):
            session = await self._repo.get(envelope.sid)
            try:
                if session is None:
                    await self._first_contact(update, decoded, now, inbound)
                else:
                    await self._existing(session, update, decoded, now, inbound)
            except StaleSession:
                logger.warning("protocol_session_conflict", sid=str(envelope.sid))

    async def _reject_unknown(
        self,
        update: BotMessageUpdate,
        decoded: DecodedEnvelope,
        reason: str,
        supported: tuple[str, ...],
        now: datetime,
    ) -> None:
        envelope = decoded.envelope
        ts = int(now.timestamp())
        text = encode_message(
            Envelope(
                v=WIRE_VERSION,
                sid=envelope.sid,
                seq=1,
                ack=envelope.seq,
                type="reject",
                body={"reason": reason, "supported": list(supported)},
                ts=ts,
                exp=ts + int(self._ttl().total_seconds()),
                nonce=self._nonce(),
            ),
            self._key,
        )
        destination = f"@{update.from_username}" if update.from_username else update.from_bot_id
        try:
            await self._sender.send_message(destination, text)
        except SendRejected as error:
            logger.warning("agent_send_rejected", sid=str(envelope.sid), reason=str(error))

    async def _first_contact(
        self, update: BotMessageUpdate, decoded: DecodedEnvelope, now: datetime, inbound: Inbound
    ) -> None:
        envelope = decoded.envelope
        if envelope.type != "hello" or envelope.seq != 1:
            await self._repo.mark(inbound)
            return
        result = await verify_hello(
            decoded, from_bot_id=update.from_bot_id, now=now, registry=self._registry
        )
        match result:
            case Rejected(authenticated=False):
                await self._repo.mark(inbound)
                return
            case Rejected(reason=reason, supported=supported):
                await self._repo.mark(inbound)
                await self._reject_unknown(update, decoded, reason, supported, now)
                return
            case KeyChanged(presented=presented):
                await self._repo.mark(inbound)
                await self._key_changed(update.from_bot_id, presented.agent_key)
                return
        assert isinstance(result, Accepted)
        if result.hello.token is not None:
            await self._join(update, decoded, result, now, inbound, result.hello.token)
            return
        if self._human_sessions is not None and await self._human_sessions.get(envelope.sid):
            await self._repo.mark(inbound)
            await self._reject_unknown(update, decoded, "session_exists", (), now)
            return
        own = await self._delegation(now)
        if own is None or await self._pair_full(update.from_bot_id, now):
            reason = "no_delegation" if own is None else "too_many_sessions"
            await self._repo.mark(inbound)
            await self._reject_unknown(update, decoded, reason, (), now)
            return
        delegation, stored = own
        session = AgentSession(
            id=envelope.sid,
            bot_id=self._bot_id,
            peer_bot_id=update.from_bot_id,
            peer_username=update.from_username,
            owner_id=self._owner,
            owner_chat_id=self._owner_user,
            mandate_id=stored.id,
            mandate_version=stored.version,
            state=NegotiationState(
                role="participant",
                me=delegation.agent_id.bytes,
                peer=result.delegation.agent_id.bytes,
            ),
            deadline=now + stored.mandate.limits.session_deadline,
            created_at=now,
            peer_agent_key=result.pin.agent_key,
            peer_delegation_expires=result.delegation.expires_at,
            peer_seq=1,
        )
        step = Step(session, stored, self._compile(stored), [], now)
        self._start_handshake(step)
        self._open_journal(step)
        self._journal_event(step, PeerMessage(direction="in", text=update.text))
        self._enqueue(step, "hello", self._hello(delegation), chain=delegation_map(delegation))
        self._announce_capabilities(step)
        step.notices.append(
            (
                tr("agent.peer_started", from_bot_id=update.from_bot_id),
                None,
            )
        )
        await self._show_reputation(step)
        await self._persist(step, 0, inbound)

    async def _join(
        self,
        update: BotMessageUpdate,
        decoded: DecodedEnvelope,
        accepted: Accepted,
        now: datetime,
        inbound: Inbound,
        token: str,
    ) -> None:
        envelope = decoded.envelope

        async def refuse(reason: str) -> None:
            await self._repo.mark(inbound)
            await self._reject_unknown(update, decoded, reason, (), now)

        if self._invitations is None or self._human_sessions is None:
            await refuse("invitations_disabled")
            return
        if sid_of(token) != envelope.sid:
            await refuse("token_mismatch")
            return
        record = await self._human_sessions.get(envelope.sid)
        own = await self._delegation(now)
        if record is None or record.closed_at is not None or record.owner_id != self._owner:
            await refuse("unknown_session")
            return
        if own is None:
            await refuse("no_delegation")
            return
        user = await self._invitations.expected_user(token)
        try:
            await self._invitations.bind_agent(
                token, VerifiedPeer(update.from_bot_id, -1 if user is None else user)
            )
        except InvitationRejected as error:
            await refuse(error.reason)
            return
        stored = await self._mandates.get(record.mandate_id)
        events = await self._journal.events(record.id)
        view = fold(events)
        compiled = self._compile(stored, self._meeting_mandate(stored, view))
        offers = {offer.hash(): offer for offer in view.history}
        if view.last_outgoing is not None:
            offers[view.last_outgoing.hash()] = view.last_outgoing
        state = NegotiationState(
            role="participant",
            me=own[0].agent_id.bytes,
            peer=accepted.delegation.agent_id.bytes,
            phase=Phase.NEGOTIATING,
            round=view.round,
            last_sent=(
                None
                if view.last_outgoing is None
                else OfferRef(view.last_outgoing.hash(), view.round)
            ),
            answered=frozenset(offer.hash() for offer in view.history),
        )
        session = AgentSession(
            id=record.id,
            bot_id=self._bot_id,
            peer_bot_id=update.from_bot_id,
            peer_username=update.from_username,
            owner_id=self._owner,
            owner_chat_id=self._owner_user,
            mandate_id=record.mandate_id,
            mandate_version=stored.version,
            state=state,
            deadline=record.deadline,
            created_at=now,
            peer_agent_key=accepted.pin.agent_key,
            peer_delegation_expires=accepted.delegation.expires_at,
            peer_seq=1,
            offers=MappingProxyType(offers),
            peer_history=tuple(
                (
                    offer.hash(),
                    (
                        compiled.utility.value(offer)
                        if compiled.grid.index_of(offer) is not None
                        else 0.0
                    ),
                )
                for offer in view.history
            ),
            timers=MappingProxyType({"reply": now + self._limits.reply_wait}),
            human_connection=record.connection_id,
            human_chat=record.counterpart_chat_id,
        )
        step = Step(session, stored, compiled, events, now)
        base = len(events)
        self._journal_event(step, PeerMessage(direction="in", text=update.text))
        self._enqueue(step, "hello", self._hello(own[0]), chain=delegation_map(own[0]))
        self._announce_capabilities(step)
        step.notices.append(
            (
                tr("agent.peer_joined", counterpart_chat_id=record.counterpart_chat_id),
                None,
            )
        )
        await self._persist(step, base, inbound)

    async def _switch_to_human(self, step: Step) -> bool:
        session = step.session
        if self._invitations is None or session.human_chat is None:
            return False
        if session.state.my_ready or session.state.terminal:
            return False
        switched = await self._invitations.repo.switch(
            session.id, agent_route(session.peer_bot_id), HUMAN
        )
        if not switched:
            return False
        step.session = replace(
            session,
            state=replace(session.state, phase=Phase.CLOSED, outcome="switched"),
            closed=True,
            timers=MappingProxyType({}),
            outbox=(),
        )
        text = tr("agent.peer_timeout_message")
        try:
            await self._sender.send_message(
                session.human_chat, text, business_connection_id=session.human_connection
            )
        except SendRejected:
            logger.warning("agent_switch_notice_failed", sid=str(session.id))
        step.notices.append((tr("agent.peer_timeout_notice"), None))
        return True

    async def _key_changed(self, bot_id: int, presented: bytes) -> None:
        if (bot_id, presented) in self._key_alerts:
            return
        self._key_alerts.add((bot_id, presented))
        fingerprint = PublicKey.from_bytes(presented).fingerprint()
        text = tr("agent.key_changed", bot_id=bot_id, fingerprint=fingerprint)
        try:
            await self._sender.send_message(self._owner_user, text)
        except SendRejected:
            logger.warning("agent_owner_notice_failed", bot=bot_id)

    async def _existing(
        self,
        session: AgentSession,
        update: BotMessageUpdate,
        decoded: DecodedEnvelope,
        now: datetime,
        inbound: Inbound,
    ) -> None:
        envelope = decoded.envelope
        if update.from_bot_id != session.peer_bot_id or session.bot_id != self._bot_id:
            await self._repo.mark(inbound)
            return
        if session.phase is Phase.HANDSHAKE and now >= self._handshake_deadline(session):
            await self._repo.mark(inbound)
            return
        if session.closed and not session.peer_agent_key:
            await self._repo.mark(inbound)
            return
        step = await self._load(session, now)
        base = len(step.events)
        if not session.peer_agent_key:
            await self._peer_hello(step, update, decoded, inbound, base)
            return
        if not decoded.verify(PublicKey.from_bytes(session.peer_agent_key)):
            await self._repo.mark(inbound)
            return
        if update.from_username:
            session = replace(session, peer_username=update.from_username)
        step.session = self._acknowledged(session, envelope.ack)
        if envelope.type in RECOVERY_TYPES:
            await self._recovery(step, decoded, inbound, base)
            return
        if envelope.type in SERVICE_TYPES or envelope.seq <= session.peer_seq:
            if envelope.type not in SERVICE_TYPES:
                self._ack(step)
            else:
                self._release_part(step)
            await self._persist(step, base, inbound)
            return
        if envelope.seq != session.peer_seq + 1:
            await self._repo.mark(replace(inbound, nonce=None, text=None))
            return
        step.session = replace(step.session, peer_seq=envelope.seq)
        if envelope.type not in SERVICE_TYPES and envelope.type not in UNJOURNALED_TYPES:
            self._journal_event(step, PeerMessage(direction="in", text=update.text))
        before = len(step.sends)
        await self._dispatch(step, decoded)
        self._release_part(step)
        if envelope.type not in SERVICE_TYPES and len(step.sends) == before:
            self._ack(step)
        await self._persist(step, base, inbound)

    @staticmethod
    def _acknowledged(session: AgentSession, ack: int) -> AgentSession:
        peer_ack = max(session.peer_ack, ack)
        outbox = tuple(item for item in session.outbox if item.recovery or item.seq > peer_ack)
        return replace(session, peer_ack=peer_ack, outbox=outbox)

    async def _peer_hello(
        self,
        step: Step,
        update: BotMessageUpdate,
        decoded: DecodedEnvelope,
        inbound: Inbound,
        base: int,
    ) -> None:
        envelope = decoded.envelope
        if envelope.type != "hello" or envelope.seq != 1:
            await self._repo.mark(replace(inbound, nonce=None, text=None))
            return
        result = await verify_hello(
            decoded, from_bot_id=update.from_bot_id, now=step.now, registry=self._registry
        )
        if isinstance(result, KeyChanged):
            await self._repo.mark(inbound)
            await self._key_changed(update.from_bot_id, result.presented.agent_key)
            return
        if not isinstance(result, Accepted):
            await self._repo.mark(inbound)
            return
        session = replace(
            step.session,
            peer_username=update.from_username or step.session.peer_username,
            peer_agent_key=result.pin.agent_key,
            peer_delegation_expires=result.delegation.expires_at,
            peer_seq=1,
            state=replace(step.session.state, peer=result.delegation.agent_id.bytes),
        )
        step.session = self._acknowledged(session, envelope.ack)
        self._journal_event(step, PeerMessage(direction="in", text=update.text))
        self._announce_capabilities(step)
        await self._show_reputation(step)
        await self._persist(step, base, inbound)

    async def _recovery(
        self, step: Step, decoded: DecodedEnvelope, inbound: Inbound, base: int
    ) -> None:
        envelope = decoded.envelope
        if envelope.seq <= step.session.peer_recovery:
            await self._repo.mark(inbound)
            return
        step.session = replace(step.session, peer_recovery=envelope.seq)
        try:
            body = parse_body(envelope.type, envelope.body)
        except InvalidEnvelope:
            await self._repo.mark(inbound)
            return
        step.recovery = True
        if isinstance(body, DecisionRequestBody):
            self._apply(step, DecisionRequested(OfferHash(body.offer_hash)))
        elif isinstance(body, DecisionBody):
            self._apply(step, PeerDecision(OfferHash(body.offer_hash), body.decision))
        step.recovery = False
        await self._persist(step, base, inbound)

    async def _refresh_calendar(self, step: Step, offer: Offer | None = None) -> None:
        calendar_managed = step.stored.mandate.calendar_schedule is not None
        mandate = await resolve_calendar_mandate(
            self._calendar_links, step.session.owner_id, step.stored.mandate, step.now
        )
        reference = offer or (step.view.pending.offer if step.view.pending else None)
        minutes = (offer_minutes(reference) if reference else None) or step.view.duration_minutes
        if minutes is None and calendar_managed:
            minutes = DEFAULT_MEETING_MINUTES
        if mandate.template == "meeting" and minutes is not None:
            starts = await meeting_starts(
                mandate, step.now, self._meeting_bookings, step.session.owner_id, step.session.id
            )
            if reference is not None and isinstance(
                start := reference.values.get("time"), datetime
            ):
                starts = (*starts, start)
            mandate = with_meeting_duration(mandate, minutes, starts=starts)
        step.compiled = await with_calendar(
            None if calendar_managed else self._calendar_links,
            step.session.owner_id,
            mandate,
            self._compile(step.stored, mandate),
            now=step.now,
            bookings=self._meeting_bookings,
            session=step.session.id,
        )

    async def _dispatch(self, step: Step, decoded: DecodedEnvelope) -> None:
        envelope = decoded.envelope
        if envelope.type in SERVICE_TYPES:
            return
        if envelope.crit:
            self._apply(step, LocalReject("unsupported"))
            return
        try:
            body = parse_body(envelope.type, envelope.body)
        except InvalidEnvelope:
            self._apply(step, LocalReject("bad_body"))
            return
        if isinstance(
            body,
            (
                CapabilitiesBody,
                PsiRequestBody,
                PsiResponseBody,
                PsiResultBody,
                OfferBody,
                AcceptBody,
            ),
        ):
            try:
                offer = (
                    body.public_offer()
                    if isinstance(body, OfferBody)
                    else (
                        step.session.offers.get(OfferHash(body.offer_hash))
                        if isinstance(body, AcceptBody)
                        else None
                    )
                )
                await self._refresh_calendar(step, offer)
            except CalendarUnavailable:
                step.notices.append((tr("agent.calendar_unavailable"), None))
                if step.session.phase is Phase.HANDSHAKE:
                    self._apply(step, Opened())
                self._apply(step, LocalReject("no_feasible_offer"))
                return
        match body:
            case DisputeBody():
                await self._peer_dispute(step, body, envelope.seq, envelope.ack)
            case DisputePartBody():
                if self._disputes is not None:
                    await self._disputes.add_part(step.session.id, body.index, body.data)
            case ClaimBody():
                await self._claim_offer(step, body)
            case FulfilledBody():
                await self._peer_fulfilled(step, body)
            case PsiRequestBody():
                await self._psi_request(step, body)
            case PsiResponseBody():
                await self._psi_response(step, body)
            case PsiResultBody():
                await self._psi_result(step, body)
            case CapabilitiesBody():
                await self._capabilities(step, body)
            case OfferBody():
                await self._peer_offer(step, body, envelope.seq)
            case AcceptBody():
                self._apply(step, PeerAccept(OfferHash(body.offer_hash)))
                if step.session.phase is Phase.AGREED:
                    await self._confirm_peer_accept(step, OfferHash(body.offer_hash), envelope.seq)
            case RejectBody():
                self._apply(step, PeerReject(body.reason))
            case CommitBody(stage="ready"):
                self._apply(step, PeerReady(OfferHash(body.offer_hash)))
            case CommitBody(decision=decision) if decision is not None:
                self._apply(step, PeerDecision(OfferHash(body.offer_hash), decision))
            case RevokeBody():
                self._apply(step, PeerRevoke(OfferHash(body.offer_hash)))
            case _:
                return

    async def _capabilities(self, step: Step, body: CapabilitiesBody) -> None:
        chosen = negotiate(self._advertised(step.compiled), Capabilities.parse(body.items))
        step.session = replace(step.session, capabilities=chosen.items())
        if REQUIRED_CAPABILITY not in chosen.chosen:
            self._apply(step, Opened())
            self._apply(step, LocalReject("unsupported"))
            return
        if step.session.phase is not Phase.HANDSHAKE:
            return
        if self._terms(step) is None and deposit_is_mandatory(step.compiled.deposit):
            self._apply(step, Opened())
            self._apply(step, LocalReject("deposit_unavailable"))
            return
        plan = self._plan(step)
        self._apply(step, Opened(private=bool(plan)))
        if step.session.state.role != "coordinator":
            return
        if plan:
            self._request_run(step, plan[0])
        else:
            await self._respond(step, None, 0)

    def _plan(self, step: Step) -> tuple[PsiPurpose, ...]:
        if self._privacy is None:
            return ()
        return self._privacy.plan(step.compiled, step.session.capabilities)

    def _run_key(self, step: Step) -> tuple[int, SessionId]:
        return self._bot_id, step.session.id

    def _request_run(self, step: Step, purpose: PsiPurpose) -> None:
        assert self._privacy is not None
        body = self._privacy.request(self._run_key(step), step.compiled, purpose)
        self._enqueue(step, "psi_request", body)

    async def _end_privacy(self, step: Step) -> None:
        if self._privacy is not None:
            self._privacy.forget(self._run_key(step))
        if step.session.phase is not Phase.PRIVACY:
            return
        self._apply(step, PrivacyDone())
        await self._open_bargaining(step)

    async def _open_bargaining(self, step: Step) -> None:
        state = step.session.state
        if (
            state.role == "coordinator"
            and state.phase is Phase.NEGOTIATING
            and state.last_sent is None
            and state.last_received is None
        ):
            await self._respond(step, None, 0)

    def _send_result(self, step: Step, verdict: PsiVerdict) -> None:
        self._enqueue(
            step,
            "psi_result",
            {"purpose": verdict.purpose, "status": verdict.status, "slot": verdict.slot},
        )

    async def _psi_request(self, step: Step, body: PsiRequestBody) -> None:
        if (
            self._privacy is None
            or step.session.state.role == "coordinator"
            or step.session.phase is not Phase.PRIVACY
            or body.purpose not in self._plan(step)
            or body.purpose in step.session.psi_runs
        ):
            self._apply(step, LocalReject("psi_limit"))
            return
        step.session = replace(step.session, psi_runs=(*step.session.psi_runs, body.purpose))
        try:
            response = self._privacy.respond(step.session.id, step.compiled, body)
        except InvalidPsiMessage:
            self._apply(step, LocalReject("psi_invalid"))
            return
        if response is None:
            self._send_result(step, PsiVerdict(body.purpose, "aborted"))
            await self._end_privacy(step)
            return
        self._enqueue(step, "psi_response", response)

    async def _psi_response(self, step: Step, body: PsiResponseBody) -> None:
        if (
            self._privacy is None
            or step.session.state.role != "coordinator"
            or step.session.phase is not Phase.PRIVACY
            or body.purpose in step.session.psi_runs
        ):
            return
        try:
            verdict = self._privacy.complete(self._run_key(step), step.compiled, body)
        except InvalidPsiMessage:
            self._apply(step, LocalReject("psi_invalid"))
            return
        if verdict is None:
            self._send_result(step, PsiVerdict(body.purpose, "aborted"))
            await self._end_privacy(step)
            return
        step.session = replace(step.session, psi_runs=(*step.session.psi_runs, body.purpose))
        if verdict.status == "empty":
            refusal = self._empty_refusal(step, verdict.purpose)
            if refusal is not None:
                self._apply(step, LocalReject(refusal))
                return
        step.session = replace(step.session, pinned_slot=verdict.slot or step.session.pinned_slot)
        self._send_result(step, verdict)
        remaining = [item for item in self._plan(step) if item not in step.session.psi_runs]
        if remaining:
            self._request_run(step, remaining[0])
        else:
            await self._end_privacy(step)

    @staticmethod
    def _empty_refusal(step: Step, purpose: PsiPurpose) -> str | None:
        if purpose == "zopa":
            return "no_zopa"
        spec = step.compiled.privacy
        return "no_common_slot" if spec is not None and spec.on_no_slot == "reject" else None

    async def _psi_result(self, step: Step, body: PsiResultBody) -> None:
        if step.session.state.role == "coordinator":
            if body.status == "aborted":
                await self._end_privacy(step)
            return
        if body.status != "aborted" and body.purpose not in step.session.psi_runs:
            self._apply(step, LocalReject("psi_invalid"))
            return
        if body.slot is not None:
            if body.slot not in free_slots(step.compiled):
                self._apply(step, LocalReject("psi_invalid"))
                return
            step.session = replace(step.session, pinned_slot=body.slot)
        remaining = [item for item in self._plan(step) if item not in step.session.psi_runs]
        if body.status == "aborted" or not remaining:
            await self._end_privacy(step)

    def _engine(self, step: Step) -> NegotiationEngine:
        return self._engines(step.compiled)

    def _own_offers(self, step: Step) -> list[Offer]:
        peers = {hash for hash, _ in step.session.peer_history}
        return [offer for hash, offer in step.session.offers.items() if hash not in peers]

    def _peer_offers(self, step: Step) -> list[Offer]:
        return [step.session.offers[hash] for hash, _ in step.session.peer_history]

    async def _peer_offer(self, step: Step, body: OfferBody, cause: int) -> None:
        offer = body.public_offer()
        hash = offer.hash()
        utility = (
            step.compiled.utility.value(offer)
            if step.compiled.grid.index_of(offer) is not None
            else 0.0
        )
        history = (*step.session.peer_history, (hash, utility))
        if stalled(history, self._limits.stall_rounds):
            step.session = replace(step.session, peer_history=history)
            self._apply(step, LocalReject("stalled"))
            return
        step.session = replace(step.session.with_offer(offer), peer_history=history)
        previous = None if body.previous is None else OfferHash(body.previous)
        self._apply(step, PeerOffer(hash, previous, body.round))
        received = step.session.state.last_received
        if received is None or received.hash != hash:
            return
        self._journal_event(step, IntentParsed(cause=cause, intent=Propose(offer=offer)))
        await self._respond(step, offer, cause)

    async def _respond(self, step: Step, incoming: Offer | None, cause: int) -> None:
        if await self._delegation_lost(step):
            return
        rounds = self._limits.rounds(step.compiled.limits.max_rounds)
        fixed = (
            None
            if step.session.pinned_slot is None
            else {slot_issue(step.compiled): step.session.pinned_slot}
        )
        choose = self._choose_meeting_offer
        if (
            choose is not None
            and incoming is not None
            and step.compiled.template == "meeting"
            and set(step.compiled.grid.ids) == {"time", "place"}
        ):
            decision = await self._meeting_response(step, incoming, rounds, fixed, choose)
            if await self._delegation_lost(step):
                return
        else:
            own_history = self._own_offers(step)
            decision = self._engine(step).decide(
                incoming,
                self._peer_offers(step),
                step.session.state.round,
                exclude=own_history,
                own_history=own_history,
                concedes_ties=not wins_tie(step.session.state),
                fixed=fixed,
            )
        match decision:
            case Accept(offer=offer):
                await self._accept(step, offer, cause)
            case Counter(offer=offer):
                if step.session.state.round >= rounds:
                    self._apply(step, LocalReject("round_limit"))
                    return
                verdict = self._authorize(step, Action("send_offer", offer))
                if not isinstance(verdict, Allow):
                    self._apply(step, LocalReject(self._reason(verdict)))
                    return
                decided = self._decided(step, cause, "send_offer", offer, "allow")
                step.session = step.session.with_offer(offer)
                self._apply(step, LocalOffer(offer.hash()))
                if decided:
                    self._journal_event(
                        step, Delivered(cause=cause, message_id=step.session.my_seq)
                    )
            case _:
                self._apply(step, LocalReject(decision.reason))

    async def _meeting_response(
        self,
        step: Step,
        incoming: Offer,
        round_limit: int,
        fixed: Mapping[str, IssueValue] | None,
        choose: MeetingOfferChoice,
    ) -> Decision:
        options: list[Accept | Counter] = []
        can_accept = all(incoming.values.get(key) == value for key, value in (fixed or {}).items())
        if can_accept and not isinstance(
            self._authorize(step, Action("accept_offer", incoming)), Deny
        ):
            options.append(Accept(incoming))
        if step.session.state.round < round_limit:
            alternatives = self._engine(step).meeting_alternatives(
                incoming,
                [*step.session.offers.values(), *step.view.own_history],
                MEETING_COUNTER_LIMIT,
                {},
                fixed=fixed,
                history=self._peer_offers(step),
            )
            options.extend(
                Counter(offer)
                for offer in alternatives
                if isinstance(self._authorize(step, Action("send_offer", offer)), Allow)
            )
        if not options:
            reason = (
                "round_limit" if step.session.state.round >= round_limit else "no_feasible_offer"
            )
            return Reject(reason)
        if len(options) == 1:
            return options[0]

        payload = self._meeting_choice_context(step, incoming, options, round_limit)
        timeout = min(
            MEETING_CHOICE_TIMEOUT,
            self._limits.reply_wait.total_seconds() / 4,
            (step.session.deadline - step.now).total_seconds() / 2,
        )
        selected = None
        if timeout > 0:
            try:
                async with asyncio.timeout(timeout):
                    selected = await choose(payload)
            except TimeoutError:
                logger.info("agent_meeting_choice_timeout")
        step.now = self._clock.now()
        if step.now >= step.session.deadline:
            return Reject("session_deadline")
        if selected is not None and 0 <= selected < len(options):
            options.insert(0, options.pop(selected))
        for option in options:
            when = meeting_time(option.offer)
            if when is not None and when > step.now:
                return option
        return Reject("no_feasible_offer")

    def _meeting_choice_context(
        self,
        step: Step,
        incoming: Offer,
        options: list[Accept | Counter],
        round_limit: int,
    ) -> dict[str, object]:
        projection = OfferProjection()

        def terms(offer: Offer) -> dict[str, object]:
            return {
                issue: value
                for issue, value in projection.project(offer).items()
                if issue in {"time", "end", "place"}
            }

        history = []
        for event in step.events:
            match event:
                case IntentParsed(intent=Propose(offer=offer)):
                    history.append({"side": "peer", "terms": terms(offer)})
                case Decided(kind="send_offer", offer=Offer() as offer, verdict="allow"):
                    history.append({"side": "envoy", "terms": terms(offer)})
        scores = [step.compiled.utility.value(option.offer) for option in options]
        ranks = {score: rank for rank, score in enumerate(sorted(set(scores), reverse=True), 1)}
        pinned = step.session.pinned_slot
        return {
            "now": step.now.isoformat(),
            "deadline": step.session.deadline.isoformat(),
            "round": step.session.state.round,
            "round_limit": round_limit,
            "pinned_time": None if pinned is None else pinned.isoformat(),
            "confirmation_required": "accept_deal" in step.compiled.escalation.always,
            "incoming": terms(incoming),
            "history": history,
            "options": [
                {
                    "id": index,
                    "action": "accept" if isinstance(option, Accept) else "counter",
                    "terms": terms(option.offer),
                    "owner_preference_rank": ranks[score],
                }
                for index, (option, score) in enumerate(zip(options, scores, strict=True))
            ],
        }

    @staticmethod
    def _reason(verdict: Verdict) -> str:
        return verdict.reason if isinstance(verdict, Deny) else "not_allowed"

    def _decided(self, step: Step, cause: int, kind: Any, offer: Offer, verdict: Any) -> bool:
        if step.view.state is not SessionState.NEGOTIATING:
            return False
        return self._journal_event(
            step, Decided(cause=cause, kind=kind, offer=offer, verdict=verdict)
        )

    async def _accept(self, step: Step, offer: Offer, cause: int, approved: bool = False) -> None:
        verdict = self._authorize(
            step,
            Action("accept_offer", offer),
            frozenset({offer.hash()}) if approved else frozenset(),
        )
        match verdict:
            case Allow():
                if not await self._reserve_meeting(step, offer):
                    self._apply(step, LocalReject("no_feasible_offer"))
                    return
                decided = self._decided(step, cause, "accept_offer", offer, "allow")
                self._apply(step, LocalAccept(offer.hash()))
                await self._ready(step, offer, cause, decided)
            case Deny(reason=reason):
                self._apply(step, LocalReject(reason))
            case _:
                self._escalate(step, offer, cause, "accept_offer")

    async def _confirm_peer_accept(
        self, step: Step, hash: OfferHash, cause: int, approved: bool = False
    ) -> None:
        offer = step.session.offers.get(hash)
        if offer is None:
            return
        verdict = self._authorize(
            step, Action("accept_offer", offer), frozenset({hash}) if approved else frozenset()
        )
        match verdict:
            case Allow():
                if not await self._reserve_meeting(step, offer):
                    self._apply(step, LocalRevoke(hash))
                    return
                decided = self._decided(step, cause, "accept_offer", offer, "allow")
                await self._ready(step, offer, cause, decided)
            case Deny():
                self._apply(step, LocalRevoke(hash))
            case _:
                self._escalate(step, offer, cause, "confirm_accept")

    async def _reserve_meeting(self, step: Step, offer: Offer) -> bool:
        interval = meeting_interval(offer) if step.compiled.template == "meeting" else None
        return (
            interval is None
            or self._meeting_bookings is None
            or await self._meeting_bookings.reserve(
                step.session.owner_id, step.session.id, interval
            )
        )

    async def _ready(self, step: Step, offer: Offer, cause: int, decided: bool) -> None:
        if decided:
            self._journal_event(step, Delivered(cause=cause, message_id=step.session.my_seq))
        step.session = replace(step.session, agreed_at=step.now, pending=None)
        terms = self._terms(step)
        if terms is None:
            self._apply(step, LocalReady(offer.hash()))
            return
        await self._open_deposit(step, offer, terms)

    async def _open_deposit(self, step: Step, offer: Offer, terms: DepositTerms) -> None:
        assert self._deposits is not None
        policy = step.compiled.deposit
        assert policy is not None
        step.session = replace(step.session, deposit_opened=True)
        record = await self._deposits.open(
            step.session.id,
            self._owner_user,
            terms.amount,
            Purpose(DEPOSIT_TITLE, DEPOSIT_NOTICE, terms.goods),
            payment_deadline=step.now + policy.payment_window,
            hold_deadline=hold_deadline(policy, offer, step.now),
        )
        if record.deposit.state is DepositState.HELD:
            self._apply(step, LocalReady(offer.hash()))
        else:
            step.notices.append(
                (
                    tr(
                        "agent.deposit_requested",
                        amount=terms.amount,
                        deposit_notice=DEPOSIT_NOTICE,
                    ),
                    None,
                )
            )

    async def on_deposit(self, record: DepositRecord) -> None:
        if record.deposit.payer != self._owner_user:
            return
        async with self._locks.for_key(record.sid):
            session = await self._repo.get(record.sid)
            if session is None or session.bot_id != self._bot_id:
                return
            step = await self._load(session, self._clock.now())
            base = len(step.events)
            state = record.deposit.state
            self._journal_event(
                step,
                DepositChanged(
                    payer=record.deposit.payer, state=state.value, amount=record.deposit.amount
                ),
            )
            text = tr(
                "agent.deposit_state", amount=record.deposit.amount, status=DEPOSIT_STATUS[state]
            )
            step.notices.append((text, None))
            await self._react_to_deposit(step, state)
            await self._persist(step, base, None)

    async def _react_to_deposit(self, step: Step, state: DepositState) -> None:
        machine = step.session.state
        agreed = machine.agreed
        waiting = machine.phase in (Phase.AGREED, Phase.COMMITTING) and not machine.my_ready
        if not waiting or agreed is None:
            return
        if state is DepositState.HELD:
            self._apply(step, LocalReady(agreed))
        elif state is DepositState.VOID:
            self._apply(step, LocalRevoke(agreed))

    def _bundle_due(self, session: AgentSession) -> bool:
        return (
            self._disputes is not None
            and session.phase is Phase.DISPUTED
            and not session.bundle_sent
        )

    async def _send_bundle(self, step: Step) -> BundleReport:
        session = step.session
        assert session.state.agreed is not None
        bundle = await self._journal.bundle(session.id)
        report = verify_bundle(
            bundle,
            sid=session.id,
            author_key=self._key.public(),
            reader_key=PublicKey.from_bytes(session.peer_agent_key),
            expected_from_author=(),
            expected_from_reader=(),
        )
        data = encode_bundle(bundle)
        parts = split_parts(data, PART_SIZE)
        step.session = replace(step.session, bundle_sent=True)
        if len(parts) > MAX_PARTS:
            logger.error("dispute_bundle_too_large", sid=str(session.id), parts=len(parts))
            step.notices.append((tr("agent.journal_too_large"), None))
            return report
        header = {
            "offer_hash": session.state.agreed,
            "bundle_hash": sha256(data).digest(),
            "parts": len(parts),
        }
        self._enqueue(step, "dispute", header)
        step.session = replace(step.session, pending_parts=tuple(enumerate(parts)))
        return report

    def _release_part(self, step: Step) -> None:
        session = step.session
        if not session.pending_parts or any(
            item.type in ("dispute", "dispute_part") for item in session.outbox
        ):
            return
        (index, data), *rest = session.pending_parts
        step.session = replace(session, pending_parts=tuple(rest))
        self._enqueue(step, "dispute_part", {"index": index, "data": data})

    async def _show_reputation(self, step: Step) -> None:
        if self._reputation is None or not step.session.peer_agent_key:
            return
        summary = await self._reputation.describe(agent_counterpart(step.session.peer_agent_key))
        step.notices.append((tr("agent.reputation", summary=summary), None))

    async def _note(self, session: AgentSession, kind: ReputationKind) -> None:
        if self._reputation is not None and session.peer_agent_key:
            await self._reputation.record(
                agent_counterpart(session.peer_agent_key), session.id, kind
            )

    async def _open_case(self, step: Step, report: BundleReport) -> None:
        session = step.session
        assert self._disputes is not None
        agreed = session.state.agreed
        assert agreed is not None
        offer = session.offers[agreed]
        terms = self._renderer.terms(offer.values)
        if self._reputation is not None:
            peer = await self._reputation.describe(agent_counterpart(session.peer_agent_key))
            terms = tr("agent.reputation_in_case", terms=terms, peer=peer)
        case = await self._disputes.open(
            session.id,
            self._bot_id,
            self._owner_user,
            agreed,
            terms,
            report,
            opened_by_me=session.disputed_by_me,
        )

        step.notices.append((tr("agent.dispute_review", terms=terms, deadline=case.deadline), None))

    async def _deal_status(self, session: AgentSession) -> str | None:
        if session.phase is Phase.RESOLVED:
            return tr("dispute.already_decided")
        if session.phase is Phase.DISPUTED and self._disputes is not None:
            case = await self._disputes.get(session.id)
            if case is not None and self._clock.now() >= case.deadline:
                return tr("dispute.expired")
            return tr("agent.dispute_pending")
        return None

    async def _open_dispute(self, sid: SessionId) -> str:
        async with self._locks.for_key(sid):
            session = await self._repo.get(sid)
            if (
                session is None
                or session.owner_id != self._owner
                or session.bot_id != self._bot_id
                or self._disputes is None
            ):
                return tr("common.decision_stale")
            agreed = session.state.agreed
            status = await self._deal_status(session)
            if status is not None:
                return status
            if session.phase is not Phase.EXECUTING or agreed is None:
                return tr("common.decision_stale")
            step = await self._load(session, self._clock.now())
            base = len(step.events)
            step.session = replace(step.session, disputed_by_me=True)
            self._journal_event(step, DisputeOpened(by="owner"))
            self._apply(step, LocalDispute(agreed))
            await self._persist(step, base, None)
        return tr("agent.dispute_opened")

    async def _peer_dispute(self, step: Step, body: DisputeBody, seq: int, ack: int) -> None:
        agreed = step.session.state.agreed
        if agreed is None or body.offer_hash != agreed or self._disputes is None:
            return
        if step.session.phase is Phase.EXECUTING:
            self._journal_event(step, DisputeOpened(by="counterpart"))
        self._apply(step, PeerDispute(agreed))
        if step.session.phase not in (Phase.DISPUTED, Phase.RESOLVED):
            return
        from_peer, from_me = self._exchanged(step, seq, ack)
        step.expectation = PeerExpectation(
            body.bundle_hash,
            body.parts,
            step.session.peer_agent_key,
            self._key.public().to_bytes(),
            from_peer,
            from_me,
        )

    def _exchanged(self, step: Step, seq: int, ack: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
        from_peer: list[str] = []
        from_me: list[str] = []
        for event in step.events:
            if not isinstance(event, PeerMessage):
                continue
            envelope = decode_message(event.text).envelope
            if envelope.type in RECOVERY_TYPES or envelope.type in UNEXPECTED_IN_BUNDLE:
                continue
            if event.direction == "in" and envelope.seq < seq:
                from_peer.append(event.text)
            elif event.direction == "out" and envelope.seq <= ack:
                from_me.append(event.text)
        return tuple(from_peer), tuple(from_me)

    async def _claim_offer(self, step: Step, body: ClaimBody) -> None:
        state = step.session.state
        if state.phase not in (Phase.DISPUTED, Phase.RESOLVED) or step.session.claim_shown:
            return
        if body.offer_hash != state.agreed:
            return
        step.session = replace(step.session, claim_shown=True)
        link = f"https://t.me/{body.bot_username}?start=claim_{body.token}"
        step.notices.append(
            (
                tr("agent.compensation", link=link),
                None,
            )
        )

    async def on_verdict(self, case: DisputeCase) -> None:
        async with self._locks.for_key(case.sid):
            session = await self._repo.get(case.sid)
            if session is None or session.bot_id != self._bot_id or session.verdict_applied:
                return
            if session.phase is not Phase.DISPUTED:
                return
            assert case.outcome is not None
            assert case.decided_by is not None
            step = await self._load(session, self._clock.now())
            base = len(step.events)
            self._journal_event(
                step, ArbiterDecided(outcome=case.outcome, decided_by=case.decided_by)
            )
            self._apply(step, Resolved())
            step.session = replace(step.session, verdict_applied=True)
            step.notices.append((tr("agent.verdict", verdict=VERDICTS[case.outcome]), None))
            await self._send_claim(step, case)
            await self._persist(step, base, None)
            if case.outcome != "favor_counterpart":
                await self._note(step.session, REPUTATION_OF[case.outcome])

    async def _send_claim(self, step: Step, case: DisputeCase) -> None:
        if case.claim_token is None or not step.session.deposit_opened or self._deposits is None:
            return
        record = await self._deposits.get(case.sid, case.owner_user)
        if record is None or record.deposit.intent != "forfeit":
            return
        username = None if self._bot_username is None else await self._bot_username()
        if username is None:
            logger.error("claim_link_without_bot_username", sid=str(case.sid))
            return
        self._enqueue(
            step,
            "claim",
            {"offer_hash": case.offer_hash, "bot_username": username, "token": case.claim_token},
        )

    async def _release_failed_deal(self, session: AgentSession) -> None:
        if self._deposits is None or not session.deposit_opened:
            return
        if session.phase in (Phase.ABORTED, Phase.REVOKED, Phase.CLOSED):
            await self._deposits.abort(session.id, self._owner_user)

    async def _peer_fulfilled(self, step: Step, body: FulfilledBody) -> None:
        state = step.session.state
        if state.phase is not Phase.EXECUTING or body.offer_hash != state.agreed:
            return
        if self._deposits is None or not step.session.deposit_opened:
            return
        await self._deposits.fulfilled(step.session.id, self._owner_user)
        step.notices.append((tr("agent.fulfillment_refund"), None))

    async def _confirm_counterpart(self, sid: SessionId) -> str:
        async with self._locks.for_key(sid):
            session = await self._repo.get(sid)
            if session is None or session.owner_id != self._owner or session.bot_id != self._bot_id:
                return tr("common.decision_stale")
            status = await self._deal_status(session)
            if status is not None:
                return status
            if session.phase is not Phase.EXECUTING or not session.deposit_opened:
                return tr("common.decision_stale")
            if session.confirmed_peer:
                return tr("agent.already_confirmed")
            agreed = session.state.agreed
            step = await self._load(session, self._clock.now())
            base = len(step.events)
            step.session = replace(step.session, confirmed_peer=True)
            self._enqueue(step, "fulfilled", {"offer_hash": agreed})
            await self._persist(step, base, None)
            await self._note(step.session, "fulfilled")
        return tr("agent.fulfillment_sent")

    def _escalate(self, step: Step, offer: Offer, cause: int, kind: Any) -> None:
        if step.view.state is SessionState.NEGOTIATING:
            self._journal_event(
                step, Decided(cause=cause, kind="accept_offer", offer=offer, verdict="escalate")
            )
            self._journal_event(
                step,
                Escalated(
                    cause=cause,
                    reason="confirm_action",
                    expires_at=step.now + step.compiled.escalation.timeout,
                ),
            )
        step.session = replace(step.session, pending=PendingOwner(cause, kind, offer.hash()))
        terms = self._renderer.terms(offer.values)
        if step.compiled.template == "meeting":
            minutes = offer_minutes(offer)
            if minutes is not None:
                terms += tr("agent.duration", minutes=minutes)
            if step.view.title:
                terms += tr("agent.title", title=step.view.title)
        explanation = meeting_decision_explanation(step.compiled, offer, accepted=True)
        if explanation:
            terms += "\n\n" + tr("renderer.explanation_block", explanation=explanation)
        data = f"{CALLBACK_PREFIX}{{}}:{step.session.id.hex}:{cause}"
        step.notices.append(
            (
                tr("agent.confirm_agreement", terms=terms),
                ReplyMarkup(
                    (
                        (
                            InlineButton(tr("common.approve"), data.format("a"), "success"),
                            InlineButton(tr("common.decline"), data.format("d"), "danger"),
                        ),
                    ),
                    rich=True,
                ),
            )
        )

    async def _delegation_lost(self, step: Step) -> bool:
        session = step.session
        own = await self._delegation(step.now)
        peer_expired = (
            session.peer_delegation_expires is not None
            and step.now >= session.peer_delegation_expires
        )
        lost = own is None or own[1].id != session.mandate_id or peer_expired
        if lost and not session.state.terminal and session.state.decision is None:
            self._apply(step, DelegationLost())
            return True
        return False

    async def on_owner_decision(self, data: str, user_id: int) -> str:
        if not data.startswith(CALLBACK_PREFIX):
            return tr("common.unknown_command")
        parts = data.removeprefix(CALLBACK_PREFIX).split(":")
        if (
            len(parts) != 3
            or parts[0] not in ("a", "d", "f", "x")
            or not fullmatch(r"[0-9]{1,20}", parts[2])
            or (parts[0] in ("f", "x") and parts[2] != "0")
        ):
            return tr("common.unknown_command")
        if owner_for_user(user_id) != self._owner:
            return tr("common.decision_stale")
        try:
            sid = SessionId(UUID(hex=parts[1]))
        except ValueError:
            return tr("common.unknown_command")
        if parts[0] == "f":
            return await self._confirm_counterpart(sid)
        if parts[0] == "x":
            return await self._open_dispute(sid)
        cause = int(parts[2])
        async with self._locks.for_key(sid):
            session = await self._repo.get(sid)
            if (
                session is None
                or session.bot_id != self._bot_id
                or session.owner_id != self._owner
                or session.pending is None
                or session.pending.cause != cause
            ):
                return tr("common.decision_stale")
            step = await self._load(session, self._clock.now())
            base = len(step.events)
            pending = session.pending
            expires = step.view.pending.expires_at if step.view.pending is not None else None
            if expires is not None and step.now >= expires:
                return tr("common.decision_expired")
            approve = parts[0] == "a"
            if approve:
                try:
                    await self._refresh_calendar(step)
                except CalendarUnavailable:
                    return tr("agent.calendar_retry")
            if step.view.pending is not None:
                self._journal_event(
                    step,
                    OwnerResolved(cause=cause, resolution="approved" if approve else "declined"),
                )
            step.session = replace(step.session, pending=None)
            offer = step.session.offers[pending.hash]
            if approve and pending.kind == "accept_offer":
                await self._accept(step, offer, -cause, approved=True)
            elif approve:
                await self._confirm_peer_accept(step, pending.hash, -cause, approved=True)
            elif pending.kind == "accept_offer":
                self._apply(step, LocalReject("owner_declined"))
            else:
                self._apply(step, LocalRevoke(pending.hash))
            await self._persist(step, base, None)
        return tr("common.approved") if approve else tr("common.declined")

    async def on_callback(self, update: CallbackUpdate) -> None:
        text = await self.on_owner_decision(update.data, update.user_id)
        if self._answerer is not None:
            await self._answerer.answer_callback(update.callback_id, text)

    async def on_command(self, update: MessageUpdate) -> None:
        arguments = " ".join((update.text or "").split()[1:])
        target = fullmatch(r"([0-9]{1,16})(?: @([A-Za-z0-9_]{5,32}))?", arguments)
        if target is None or int(target[1]) == 0:
            reply = tr("agent.command_help")
        else:
            try:
                await self.open(
                    int(target[1]), owner_for_user(update.user_id), peer_username=target[2]
                )
            except PermissionError as error:
                reply = tr("agent.start_error", error=error)
            else:
                reply = tr("agent.started")
        try:
            await self._sender.send_message(update.chat_id, reply)
        except SendRejected:
            logger.warning("agent_owner_notice_failed", chat=update.chat_id)

    @property
    def owner_id(self) -> OwnerId:
        return self._owner

    async def pending_escalation(self, sid: SessionId) -> tuple[int, OfferHash, datetime] | None:
        session = await self._repo.get(sid)
        if (
            session is None
            or session.bot_id != self._bot_id
            or session.pending is None
            or session.owner_id != self._owner
        ):
            return None
        view = fold(await self._journal.events(sid))
        expires = view.pending.expires_at if view.pending is not None else None
        if expires is None:
            expires = session.created_at + self._limits.reply_wait
        return session.pending.cause, session.pending.hash, expires

    async def resolve_signed(self, sid: SessionId, cause: int, approve: bool) -> str:
        data = f"{CALLBACK_PREFIX}{'a' if approve else 'd'}:{sid.hex}:{cause}"
        return await self.on_owner_decision(data, self._owner_user)

    def fingerprint(self) -> str:
        return self._key.public().fingerprint()

    async def run_due(self, now: datetime) -> None:
        for session in await self._repo.due(now):
            async with self._locks.for_key(session.id):
                current = await self._repo.get(session.id)
                if current is None:
                    continue
                try:
                    await self._tick(current, now)
                except StaleSession:
                    logger.warning("protocol_session_conflict", sid=str(session.id))

    async def _tick(self, session: AgentSession, now: datetime) -> None:
        step = await self._load(session, now)
        base = len(step.events)
        if session.phase is Phase.HANDSHAKE and now >= self._handshake_deadline(session):
            step.session = replace(session, outbox=())
            self._apply(step, TimerFired("reply"))
            await self._persist(step, base, None)
            return
        resend: list[str] = []
        outbox: list[OutboxItem] = []
        for item in session.outbox:
            if item.deadline <= now:
                continue
            if item.next_at <= now:
                resend.append(item.text)
                item = replace(
                    item, attempts=item.attempts + 1, next_at=now + self._limits.retry_interval
                )
            outbox.append(item)
        step.session = replace(session, outbox=tuple(outbox))
        private = session.phase is Phase.PRIVACY
        for timer, due in sorted(session.timers.items(), key=lambda entry: entry[1]):
            if due <= now and timer in step.session.timers:
                timers = {key: value for key, value in step.session.timers.items() if key != timer}
                step.session = replace(step.session, timers=MappingProxyType(timers))
                if timer == "reply" and await self._switch_to_human(step):
                    break
                self._apply(step, TimerFired(timer))
        if private and step.session.phase is Phase.NEGOTIATING:
            try:
                await self._refresh_calendar(step)
            except CalendarUnavailable:
                step.notices.append((tr("agent.calendar_unavailable"), None))
                self._apply(step, LocalReject("no_feasible_offer"))
            else:
                await self._open_bargaining(step)
        bargaining = step.session.phase in (Phase.PRIVACY, Phase.NEGOTIATING)
        if bargaining and now >= step.session.deadline:
            self._apply(step, LocalReject("session_deadline"))
        elif step.session.phase in (Phase.PRIVACY, Phase.NEGOTIATING, Phase.AGREED):
            await self._delegation_lost(step)
        step.sends[:0] = resend
        await self._persist(step, base, None)
