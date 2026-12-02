from dataclasses import replace
from datetime import timedelta
from uuid import uuid7

import pytest
from sqlalchemy import text

from envoy.app.deposit_ports import DepositRecord, InMemoryDepositRepository, StaleDeposit
from envoy.crypto.aead import ContentCipher
from envoy.domain.ids import SessionId
from envoy.execution.deposit import DepositState, open_deposit
from envoy.payments.ports import Purpose
from envoy.persistence.payment_repo import PgDepositRepository
from envoy.ports.rng import SystemRng
from tests.support.sessions import T0

PURPOSE = Purpose("Залог", "секретное-описание", "digital_service")


@pytest.fixture(params=["memory", "postgres"])
def repo(request):
    if request.param == "memory":
        return InMemoryDepositRepository()
    cipher = ContentCipher(SystemRng())
    return PgDepositRepository(
        request.getfixturevalue("pg_session_factory"), cipher, cipher.generate_key()
    )


def record(payer: int = 7, sid: SessionId | None = None, charge: str = "c1") -> DepositRecord:
    deposit = open_deposit(
        payer=payer,
        amount=50,
        payment_deadline=T0 + timedelta(minutes=15),
        hold_deadline=T0 + timedelta(days=7),
        now=T0,
    ).deposit
    return DepositRecord(sid or SessionId(uuid7()), charge, PURPOSE, deposit)


async def test_a_record_round_trips_with_its_version(repo) -> None:
    saved = await repo.save(record())
    assert saved.version == 1
    assert await repo.get(saved.sid, 7) == saved
    assert await repo.by_charge("c1") == saved
    assert await repo.get(saved.sid, 8) is None
    assert await repo.by_charge("missing") is None


async def test_one_deposit_exists_per_session_and_payer(repo) -> None:
    first = await repo.save(record())
    with pytest.raises(StaleDeposit):
        await repo.save(record(sid=first.sid, charge="c2"))
    second = await repo.save(record(payer=8, sid=first.sid, charge="c3"))
    found = await repo.for_session(first.sid)
    assert sorted(item.deposit.payer for item in found) == [7, second.deposit.payer]


async def test_a_stale_version_is_refused_and_records_no_event(repo) -> None:
    saved = await repo.save(record())
    await repo.save(saved)
    with pytest.raises(StaleDeposit):
        await repo.save(saved, event_id="paid:c1")
    assert not await repo.event_seen("paid:c1")


async def test_events_are_remembered_with_the_transition(repo) -> None:
    saved = await repo.save(record())
    await repo.save(saved, event_id="paid:c1")
    assert await repo.event_seen("paid:c1")


async def test_due_and_unreported_follow_the_deposit(repo) -> None:
    saved = await repo.save(record())
    assert [item.sid for item in await repo.due(T0)] == [saved.sid]
    assert await repo.due(T0 - timedelta(seconds=1)) == []
    assert [item.sid for item in await repo.unreported()] == [saved.sid]
    reported = await repo.save(replace(saved, reported=DepositState.RESERVED))
    assert await repo.unreported() == []
    settled = replace(reported.deposit, state=DepositState.REFUNDED, outbox=())
    await repo.save(replace(reported, deposit=settled))
    assert await repo.due(T0 + timedelta(days=30)) == []
    assert len(await repo.unreported()) == 1


async def test_postgres_keeps_the_purpose_encrypted(pg_session_factory) -> None:
    cipher = ContentCipher(SystemRng())
    repo = PgDepositRepository(pg_session_factory, cipher, cipher.generate_key())
    await repo.save(record())
    async with pg_session_factory() as db:
        body = await db.scalar(text("SELECT body_ciphertext FROM deposits"))
    assert "секретное-описание".encode() not in body
