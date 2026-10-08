from datetime import timedelta
from uuid import uuid7

import pytest

from envoy.app.reputation import InMemoryReputationRepository
from envoy.domain.ids import SessionId
from envoy.execution.reputation import ReputationEvent
from envoy.persistence.reputation_repo import PgReputationRepository
from tests.support.sessions import T0


@pytest.fixture(params=["memory", "postgres"])
def repo(request):
    if request.param == "memory":
        return InMemoryReputationRepository()
    return PgReputationRepository(request.getfixturevalue("pg_session_factory"))


async def test_events_are_recorded_once_per_session_and_kind(repo) -> None:
    sid = SessionId(uuid7())
    await repo.record("agent:aa", sid, "fulfilled", T0)
    await repo.record("agent:aa", sid, "fulfilled", T0 + timedelta(days=1))
    await repo.record("agent:aa", sid, "disputed", T0 + timedelta(days=2))
    await repo.record("agent:bb", sid, "breached", T0)
    assert await repo.history("agent:aa") == [
        ReputationEvent("fulfilled", T0),
        ReputationEvent("disputed", T0 + timedelta(days=2)),
    ]
    assert await repo.history("agent:cc") == []
