import pytest

from envoy.domain.events import Decided, Delivered, Escalated
from envoy.domain.ids import owner_for_user
from envoy.domain.session import SessionState, fold
from envoy.domain.telegram import (
    BusinessConnection,
    BusinessConnectionUpdate,
    BusinessMessageUpdate,
)
from tests.integration.test_meeting_e2e import CONNECTION, COUNTERPART, OWNER, build
from tests.support.harness import MEETING_START, message_is, propose
from tests.support.mandates import SLOTS, meeting_mandate
from tests.support.scripted_llm import ScriptedLanguageModel


class SimulatedCrash(BaseException):
    pass


def business(update_id: int, user: int, text: str) -> BusinessMessageUpdate:
    return BusinessMessageUpdate(
        update_id, CONNECTION, COUNTERPART, user, message_id=update_id, text=text
    )


async def prepare(driver, mandate) -> None:
    store = driver.app.pipeline.stores.mandates
    draft = await store.save_draft(owner_for_user(OWNER), mandate, b"s" * 32)
    await driver.callback(f"mandate_confirm:{draft.id}")
    await driver.feed(
        BusinessConnectionUpdate(driver.next_id(), BusinessConnection(CONNECTION, OWNER, OWNER))
    )
    await driver.feed(business(900, COUNTERPART, "привет"))


def postgres_driver(pg_url, llm=None):
    return build(
        start=MEETING_START,
        model=llm or ScriptedLanguageModel(),
        journal_store="postgres",
        database_url=pg_url,
    )


async def session_events(driver):
    sessions = driver.app.pipeline.stores.sessions
    record = (await sessions.list_active())[0]
    return record, await driver.app.pipeline.stores.journal.events(record.id)


async def test_process_killed_after_decision_before_send_resumes_and_sends_once(
    pg_url, pg_session_factory, mocker
) -> None:
    first = postgres_driver(pg_url)
    try:
        await prepare(first, meeting_mandate())

        async def crash_before_send(key, expected):
            raise SimulatedCrash

        mocker.patch.object(
            first.app.pipeline.stores.delivery, "claim", side_effect=crash_before_send
        )
        with pytest.raises(SimulatedCrash):
            await first.feed(business(901, OWNER, "/envoy"))
        _, events = await session_events(first)
        assert [e for e in events if isinstance(e, Decided)]
        assert not [e for e in events if isinstance(e, Delivered)]
    finally:
        await first.app.close()
    second = postgres_driver(pg_url)
    try:
        await second.feed(business(901, OWNER, "/envoy"))
        await second.app.runtime._recovery.resume()
        await second.feed(business(901, OWNER, "/envoy"))
        record, events = await session_events(second)
        delivered = [e for e in events if isinstance(e, Delivered)]
        assert len(delivered) == 1
        questions = [text for text in second.counterpart_texts() if "когда и где" in text.lower()]
        assert len(questions) == 1
        assert fold(events).state is SessionState.NEGOTIATING
        assert fold(events).undelivered == ()
    finally:
        await second.app.close()


async def test_process_killed_with_pending_escalation_keeps_timeout_job(
    pg_url, pg_session_factory, mocker
) -> None:
    llm = ScriptedLanguageModel()
    llm.add(message_is("в офисе в девять"), propose(SLOTS[0].isoformat(), "office"))
    first = postgres_driver(pg_url, llm)
    try:
        await prepare(first, meeting_mandate(escalation={"always": ["accept_deal"]}))
        await first.feed(business(901, OWNER, "/envoy"))
        scheduler = first.app.pipeline.steps.scheduler
        original = scheduler.schedule

        async def crash_on_escalation(job):
            if job.kind == "escalation_timeout":
                raise SimulatedCrash
            await original(job)

        patched = mocker.patch.object(scheduler, "schedule", side_effect=crash_on_escalation)
        with pytest.raises(SimulatedCrash):
            await first.feed(business(902, COUNTERPART, "в офисе в девять"))
        mocker.stop(patched)
        record, events = await session_events(first)
        assert any(isinstance(e, Escalated) and e.reason == "confirm_action" for e in events)
        assert not [j for j in await scheduler.pending(record.id) if j.kind == "escalation_timeout"]
    finally:
        await first.app.close()
    second = postgres_driver(pg_url, llm)
    try:
        await second.app.runtime._recovery.resume()
        record, events = await session_events(second)
        jobs = await second.app.pipeline.stores.scheduler.pending(record.id)
        timeout = [job for job in jobs if job.kind == "escalation_timeout"]
        assert len(timeout) == 1
        assert timeout[0].run_at == fold(events).pending.expires_at
        assert fold(events).state is SessionState.PENDING_OWNER
    finally:
        await second.app.close()


@pytest.mark.parametrize("boundary", ["reservation", "decided", "accepted_send"])
async def test_meeting_confirmation_recovers_at_write_boundaries(
    pg_url, pg_session_factory, mocker, boundary
) -> None:
    from datetime import timedelta

    from envoy.app.session_flow import session_id_for

    model = ScriptedLanguageModel()
    update = business(902, COUNTERPART, "в офисе в девять")
    model.add(message_is("в офисе в девять"), propose(SLOTS[0].isoformat(), "office"))
    owner = owner_for_user(OWNER)
    competitor = session_id_for(CONNECTION, 123, 123)
    interval = (SLOTS[0], SLOTS[0] + timedelta(seconds=1))
    first = postgres_driver(pg_url, model)
    try:
        await prepare(first, meeting_mandate())
        await first.feed(business(901, OWNER, "/envoy"))
        stores = first.app.pipeline.stores
        if boundary == "reservation":
            reserve = stores.meeting_bookings.reserve

            async def crash_after_reservation(*args):
                assert await reserve(*args)
                raise SimulatedCrash

            patch = mocker.patch.object(
                stores.meeting_bookings, "reserve", side_effect=crash_after_reservation
            )
        elif boundary == "decided":
            patch = mocker.patch.object(stores.sessions, "mark_agreed", side_effect=SimulatedCrash)
        else:
            resolve = stores.delivery.resolve

            async def crash_after_send(key, delivery):
                if key.endswith(":counterpart:902"):
                    assert delivery.state == "sent"
                    raise SimulatedCrash
                await resolve(key, delivery)

            patch = mocker.patch.object(stores.delivery, "resolve", side_effect=crash_after_send)
        with pytest.raises(SimulatedCrash):
            await first.feed(update)
        mocker.stop(patch)
        record, events = await session_events(first)
        confirmations = [
            event for event in events if isinstance(event, Decided) and event.kind == "accept_offer"
        ]
        assert bool(confirmations) == (boundary != "reservation")
        assert not await stores.meeting_bookings.reserve(owner, competitor, interval)
        if boundary == "decided":
            assert record.agreed_at is None
        if boundary == "accepted_send":
            assert sum("Договорились" in text for text in first.counterpart_texts()) == 1
    finally:
        await first.app.close()

    restarted = postgres_driver(pg_url, model)
    try:
        await restarted.app.runtime._recovery.resume()
        stores = restarted.app.pipeline.stores
        if boundary == "reservation":
            assert await stores.meeting_bookings.reserve(owner, competitor, interval)
            await stores.meeting_bookings.release(owner, competitor)
            await restarted.feed(update)
        await restarted.app.runtime._recovery.resume()
        assert len(await restarted.app.pipeline.execution.upcoming(owner)) == 1
        assert not await stores.meeting_bookings.reserve(owner, competitor, interval)
        jobs = await stores.scheduler.pending(record.id)
        assert [job.kind for job in jobs].count("commitment_reminder") == 1
        confirmations_sent = sum("Договорились" in text for text in restarted.counterpart_texts())
        assert confirmations_sent == (0 if boundary == "accepted_send" else 1)
    finally:
        await restarted.app.close()


async def kill_after_persisted_decision(pg_url):
    """Child process deliberately dies without executing shutdown handlers."""
    import os
    import signal

    driver = postgres_driver(pg_url)
    await prepare(driver, meeting_mandate())

    async def kill_before_claim(key, expected):
        _, events = await session_events(driver)
        assert any(isinstance(event, Decided) for event in events)
        assert not any(isinstance(event, Delivered) for event in events)
        os.kill(os.getpid(), signal.SIGKILL)

    driver.app.pipeline.stores.delivery.claim = kill_before_claim
    await driver.feed(business(901, OWNER, "/envoy"))
    raise AssertionError("Expected SIGKILL before delivery")


async def test_real_process_kill_recovers_persisted_decision(pg_url, pg_session_factory) -> None:
    import asyncio
    import os
    import signal
    import sys
    from time import perf_counter

    worker = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import asyncio, os; "
        "from tests.integration.test_crash_recovery import kill_after_persisted_decision; "
        "asyncio.run(kill_after_persisted_decision(os.environ['ENVOY_CRASH_TEST_URL']))",
        env={**os.environ, "ENVOY_CRASH_TEST_URL": pg_url},
    )
    try:
        assert await asyncio.wait_for(worker.wait(), timeout=60) == -signal.SIGKILL
    finally:
        if worker.returncode is None:
            worker.kill()
            await worker.wait()

    restarted = postgres_driver(pg_url)
    try:
        record, before = await session_events(restarted)
        assert any(isinstance(event, Decided) for event in before)
        assert not any(isinstance(event, Delivered) for event in before)
        started = perf_counter()
        await restarted.app.runtime._recovery.resume()
        recovery_ms = (perf_counter() - started) * 1000
        await restarted.feed(business(901, OWNER, "/envoy"))
        await restarted.app.runtime._recovery.resume()
        await restarted.feed(business(901, OWNER, "/envoy"))
        recovered, events = await session_events(restarted)
        assert recovered.id == record.id
        assert events[: len(before)] == before
        assert sum(isinstance(event, Decided) for event in events) == sum(
            isinstance(event, Decided) for event in before
        )
        assert sum(isinstance(event, Delivered) for event in events) == 1
        assert fold(events).state is SessionState.NEGOTIATING
        assert fold(events).undelivered == ()
        questions = [
            text for text in restarted.counterpart_texts() if "когда и где" in text.lower()
        ]
        assert len(questions) == 1
        print(f"SIGKILL recovery_ms={recovery_ms:.3f}; decisions_preserved; deliveries=1")
    finally:
        await restarted.app.close()
