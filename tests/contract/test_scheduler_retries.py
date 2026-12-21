from datetime import timedelta
from uuid import UUID

import pytest

from envoy.app.jobs import ScheduledJobs
from envoy.app.memory import InMemoryScheduler
from envoy.app.ports import Job
from envoy.domain.ids import SessionId
from envoy.persistence.state_stores import PgScheduler
from envoy.ports.clock import FixedClock
from tests.support.sessions import T0


@pytest.fixture(params=["memory", "postgres"])
def scheduler_factory(request):
    if request.param == "memory":
        scheduler = InMemoryScheduler()
        return lambda: scheduler
    sessions = request.getfixturevalue("pg_session_factory")
    return lambda: PgScheduler(sessions)


async def test_job_retry_survives_restart_and_allows_other_jobs(scheduler_factory) -> None:
    scheduler = scheduler_factory()
    clock = FixedClock(T0)
    identity = SessionId(UUID(int=1))
    first = Job("a", "commitment_reminder", identity, T0)
    other = Job("b", "commitment_reminder", identity, T0)
    await scheduler.schedule(first)
    await scheduler.schedule(other)
    calls = []

    async def execute(job: Job) -> None:
        calls.append(job.key)
        if job.key == first.key:
            raise OSError("test failure")
        await scheduler.complete(job.key)

    await ScheduledJobs(scheduler, execute, clock).run_due()
    assert calls == ["a", "b"]
    scheduler = scheduler_factory()
    runner = ScheduledJobs(scheduler, execute, clock)
    await runner.run_due()
    assert calls == ["a", "b"]
    await scheduler.set_paused(first.key, True)
    clock.advance(timedelta(minutes=2))
    await runner.run_due()
    assert calls == ["a", "b"]
    await scheduler.set_paused(first.key, False)
    for _ in range(4):
        await runner.run_due()
        clock.advance(timedelta(minutes=2))
    assert calls.count("a") == 5
    [failed] = await scheduler.failed()
    assert (failed.attempts, failed.failure) == (5, "OSError")
    assert await scheduler.replay(first.key)
    assert (await scheduler.due(clock.now()))[0].attempts == 0
    await scheduler.cancel(first.key)
    assert await scheduler.due(clock.now()) == []


async def test_due_jobs_are_bounded_and_ordered(scheduler_factory) -> None:
    scheduler = scheduler_factory()
    identity = SessionId(UUID(int=1))
    for index in reversed(range(40)):
        await scheduler.schedule(Job(f"{index:02}", "commitment_reminder", identity, T0))
    assert [job.key for job in await scheduler.due(T0)] == [f"{i:02}" for i in range(32)]
