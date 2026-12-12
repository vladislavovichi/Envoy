from datetime import timedelta

from envoy.domain.events import ChecklistOpened, CommitmentDone, Outcome
from envoy.domain.session import SessionState
from envoy.llm.translator import IntentWire
from tests.support.harness import COUNTERPART, OWNER_USER, build_harness, propose
from tests.support.mandates import SLOTS


async def agreed(*, legacy: bool = False, minutes_before: int = 120):
    harness = build_harness()
    harness.clock.advance(SLOTS[0] - harness.clock.now() - timedelta(minutes=minutes_before))
    await harness.connect()
    await harness.activate()
    await harness.counterpart("привет", IntentWire(kind="unclear"))
    await harness.owner_in_chat("/envoy")
    await harness.counterpart("офис в 9", propose(SLOTS[0].isoformat(), "office"))
    if legacy:
        steps = harness.pipeline.steps
        ctx = await steps.load(await harness.session())
        await steps.append(ctx, ChecklistOpened(items=("Владелец", "Собеседник")))
    return harness


async def test_owner_can_agree_another_meeting_on_the_same_day() -> None:
    harness = await agreed()
    first = await harness.session()
    harness.clock.advance(timedelta(hours=2))
    await harness.run_due_jobs()
    assert (await harness.view()).outcome is Outcome.agreed
    await harness.owner_in_chat("/envoy")
    await harness.counterpart("офис в 10", propose(SLOTS[1].isoformat(), "office"))
    assert (await harness.session()).id != first.id
    assert (await harness.view()).state is SessionState.AGREED


async def test_agreement_notifies_owner_once_and_ignores_unrelated_checklists() -> None:
    harness = await agreed()
    await harness.done(OWNER_USER, 1)
    await harness.done(COUNTERPART, 2)
    await harness.pipeline.processor.resume(await harness.session())
    assert not harness.transport.checklists
    view = await harness.view()
    assert view.state is SessionState.AGREED
    assert not view.commitments_done
    assert sum(text.startswith("Сделка согласована") for text in harness.to_owner()) == 1


async def test_owner_and_counterpart_marks_map_to_parties() -> None:
    harness = await agreed(legacy=True)
    await harness.done(OWNER_USER, 1)
    await harness.done(COUNTERPART, 1)
    view = await harness.view()
    assert view.commitments_done == {("owner", 0), ("counterpart", 0)}
    assert view.state is SessionState.EXECUTING


async def test_duplicate_done_update_is_idempotent() -> None:
    harness = await agreed(legacy=True)
    update = await harness.done(OWNER_USER, 1)
    await harness.feed(update)
    await harness.done(OWNER_USER, 1, 7)
    done = [event for event in await harness.events() if isinstance(event, CommitmentDone)]
    assert done == [CommitmentDone(party="owner", index=0)]


async def test_closed_fulfilled_after_all_marked() -> None:
    harness = await agreed(legacy=True)
    await harness.done(OWNER_USER, 1)
    await harness.done(COUNTERPART, 2)
    view = await harness.view()
    assert (view.state, view.outcome) == (SessionState.CLOSED, Outcome.fulfilled)
    assert await harness.pipeline.stores.scheduler.pending((await harness.session()).id) == []
    assert "Встреча состоялась" in harness.to_owner()[-1]


async def test_legacy_deadline_job_closes_expired() -> None:
    harness = await agreed(legacy=True)
    await harness.done(OWNER_USER, 1)
    harness.clock.advance(timedelta(days=3))
    await harness.run_due_jobs()
    view = await harness.view()
    assert (view.state, view.outcome) == (SessionState.CLOSED, Outcome.expired)


async def test_negotiation_deadline_does_not_close_execution() -> None:
    harness = await agreed()
    record = await harness.session()
    jobs = await harness.pipeline.stores.scheduler.pending(record.id)
    negotiation = next(job for job in jobs if job.key.endswith(":deadline"))
    await harness.pipeline.processor.run_job(negotiation)
    assert (await harness.view()).state is SessionState.AGREED


async def test_reminder_scheduled_before_meeting() -> None:
    harness = await agreed()
    record = await harness.session()
    jobs = {job.kind: job for job in await harness.pipeline.stores.scheduler.pending(record.id)}
    view = await harness.view()
    meeting = view.agreed.values["time"]
    assert jobs["commitment_reminder"].run_at == max(
        meeting - timedelta(hours=1), harness.clock.now()
    )
    await harness.pipeline.processor.run_job(jobs["commitment_reminder"])
    assert harness.to_owner()[-1].startswith("Напоминание")
    assert harness.to_counterpart()[-1].startswith("Напоминание о встрече")


async def test_nearby_meeting_does_not_send_an_immediate_reminder() -> None:
    harness = await agreed(minutes_before=20)
    await harness.run_due_jobs()
    assert harness.to_counterpart()[-1].startswith("Договорились")


async def test_delayed_reminder_is_skipped_and_meeting_frees_active_slot() -> None:
    harness = await agreed()
    harness.clock.advance(timedelta(hours=2))
    await harness.run_due_jobs()
    assert not any(
        t.startswith("Напоминание") for t in harness.to_counterpart() + harness.to_owner()
    )
    assert not await harness.pipeline.stores.sessions.list_active()
    assert (await harness.view()).outcome is Outcome.agreed
    assert not await harness.pipeline.stores.scheduler.pending((await harness.session()).id)
