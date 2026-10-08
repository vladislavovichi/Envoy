from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from typing import Literal, Protocol, cast
from uuid import UUID

from envoy.domain.canonical import decode, encode
from envoy.domain.ids import SessionId
from envoy.journal.bundle import BundleReport

type Outcome = Literal["favor_owner", "favor_counterpart", "refund_both"]


class StaleCase(Exception):
    pass


@dataclass(frozen=True)
class PeerExpectation:
    bundle_hash: bytes
    total: int
    peer_key: bytes
    own_key: bytes
    from_peer: tuple[str, ...]
    from_me: tuple[str, ...]


@dataclass(frozen=True)
class DisputeCase:
    sid: SessionId
    bot_id: int
    owner_user: int
    offer_hash: bytes
    terms: str
    opened_by_me: bool
    opened_at: datetime
    deadline: datetime
    own_report: BundleReport
    expected: PeerExpectation | None = None
    parts: Mapping[int, bytes] = field(default_factory=dict)
    peer_report: BundleReport | None = None
    outcome: Outcome | None = None
    decided_by: int | None = None
    claim_token: str | None = None
    claim_hash: bytes | None = None
    claim_deadline: datetime | None = None
    claimed_by: int | None = None
    version: int = 0

    @property
    def total(self) -> int:
        return 0 if self.expected is None else self.expected.total


class DisputeRepository(Protocol):
    async def get(self, sid: SessionId) -> DisputeCase | None: ...
    async def by_claim(self, claim_hash: bytes) -> DisputeCase | None: ...
    async def save(self, case: DisputeCase) -> DisputeCase: ...


def _report(raw: list[object] | None) -> BundleReport | None:
    if raw is None:
        return None
    chain, signatures, offer, disclosed, withheld, problems = raw
    return BundleReport(
        bool(chain),
        bool(signatures),
        cast("bytes | None", offer),
        cast(int, disclosed),
        cast(int, withheld),
        tuple(cast("list[str]", problems)),
    )


def _report_row(report: BundleReport | None) -> list[object] | None:
    if report is None:
        return None
    return [
        report.chain_ok,
        report.signatures_ok,
        report.agreed_offer,
        report.disclosed,
        report.withheld,
        list(report.problems),
    ]


def encode_case(case: DisputeCase) -> bytes:
    expected = case.expected
    values = {
        "sid": case.sid,
        "bot_id": case.bot_id,
        "owner_user": case.owner_user,
        "offer_hash": case.offer_hash,
        "terms": case.terms,
        "opened_by_me": case.opened_by_me,
        "opened_at": case.opened_at,
        "deadline": case.deadline,
        "own_report": _report_row(case.own_report),
        "expected": None if expected is None else asdict(expected),
        "parts": [[index, data] for index, data in sorted(case.parts.items())],
        "peer_report": _report_row(case.peer_report),
        "outcome": case.outcome,
        "decided_by": case.decided_by,
        "claim_token": case.claim_token,
        "claim_hash": case.claim_hash,
        "claim_deadline": case.claim_deadline,
        "claimed_by": case.claimed_by,
        "version": case.version,
    }
    return encode(values)


def decode_case(data: bytes) -> DisputeCase:
    raw = decode(data)
    expected = raw["expected"]
    own = _report(raw["own_report"])
    assert own is not None
    return DisputeCase(
        sid=SessionId(cast(UUID, raw["sid"])),
        bot_id=raw["bot_id"],
        owner_user=raw["owner_user"],
        offer_hash=raw["offer_hash"],
        terms=raw["terms"],
        opened_by_me=raw["opened_by_me"],
        opened_at=raw["opened_at"],
        deadline=raw["deadline"],
        own_report=own,
        expected=(
            None
            if expected is None
            else PeerExpectation(
                expected["bundle_hash"],
                expected["total"],
                expected["peer_key"],
                expected["own_key"],
                tuple(expected["from_peer"]),
                tuple(expected["from_me"]),
            )
        ),
        parts={index: part for index, part in raw["parts"]},
        peer_report=_report(raw["peer_report"]),
        outcome=raw["outcome"],
        decided_by=raw["decided_by"],
        claim_token=raw["claim_token"],
        claim_hash=raw["claim_hash"],
        claim_deadline=raw["claim_deadline"],
        claimed_by=raw["claimed_by"],
        version=raw["version"],
    )


class InMemoryDisputeRepository:
    def __init__(self) -> None:
        self._cases: dict[SessionId, bytes] = {}

    async def get(self, sid: SessionId) -> DisputeCase | None:
        data = self._cases.get(sid)
        return None if data is None else decode_case(data)

    async def by_claim(self, claim_hash: bytes) -> DisputeCase | None:
        cases = (decode_case(data) for data in self._cases.values())
        return next((case for case in cases if case.claim_hash == claim_hash), None)

    async def save(self, case: DisputeCase) -> DisputeCase:
        current = self._cases.get(case.sid)
        stored = 0 if current is None else decode_case(current).version
        if stored != case.version:
            raise StaleCase(str(case.sid))
        saved = replace(case, version=case.version + 1)
        self._cases[case.sid] = encode_case(saved)
        return saved
