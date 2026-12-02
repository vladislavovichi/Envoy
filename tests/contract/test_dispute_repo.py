from dataclasses import replace
from datetime import timedelta
from uuid import uuid7

import pytest

from envoy.app.dispute_ports import (
    DisputeCase,
    InMemoryDisputeRepository,
    PeerExpectation,
    StaleCase,
)
from envoy.crypto.aead import ContentCipher
from envoy.domain.ids import SessionId
from envoy.journal.bundle import BundleReport
from envoy.persistence.dispute_repo import PgDisputeRepository
from envoy.ports.rng import SystemRng
from tests.support.sessions import T0

REPORT = BundleReport(True, True, b"o" * 32, 5, 3, ())


@pytest.fixture(params=["memory", "postgres"])
def repo(request):
    if request.param == "memory":
        return InMemoryDisputeRepository()
    cipher = ContentCipher(SystemRng())
    return PgDisputeRepository(
        request.getfixturevalue("pg_session_factory"), cipher, cipher.generate_key()
    )


def case() -> DisputeCase:
    return DisputeCase(
        sid=SessionId(uuid7()),
        bot_id=501,
        owner_user=7,
        offer_hash=b"o" * 32,
        terms="time: 10:00",
        opened_by_me=True,
        opened_at=T0,
        deadline=T0 + timedelta(days=7),
        own_report=REPORT,
    )


async def test_a_full_case_round_trips(repo) -> None:
    saved = await repo.save(case())
    expectation = PeerExpectation(b"h" * 32, 2, b"p" * 32, b"q" * 32, ("a",), ("b",))
    full = await repo.save(
        replace(
            saved,
            expected=expectation,
            parts={0: b"x", 1: b"y"},
            peer_report=replace(REPORT, problems=("missing_messages",)),
            outcome="favor_counterpart",
            decided_by=9001,
            claim_token="t" * 32,
            claim_hash=b"c" * 32,
            claim_deadline=T0 + timedelta(days=30),
            claimed_by=8,
        )
    )
    assert await repo.get(full.sid) == full
    assert await repo.by_claim(b"c" * 32) == full
    assert await repo.by_claim(b"z" * 32) is None


async def test_a_stale_case_is_refused(repo) -> None:
    saved = await repo.save(case())
    await repo.save(saved)
    with pytest.raises(StaleCase):
        await repo.save(saved)


async def test_an_unknown_session_has_no_case(repo) -> None:
    assert await repo.get(SessionId(uuid7())) is None
