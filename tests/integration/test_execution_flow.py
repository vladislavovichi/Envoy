from datetime import timedelta

import pytest

from envoy.domain.events import ChecklistOpened, CommitmentDone, Outcome
from envoy.domain.session import SessionState
from envoy.domain.telegram import InlineButton
from envoy.llm.translator import IntentWire
from envoy.telegram.ports import SendRejected
from tests.support.harness import COUNTERPART, OWNER_USER, build_harness, propose
from tests.support.mandates import SLOTS


async def agreed(*, legacy: bool = False, minutes_before: int = 120):
    harness = build_harness()
    harness.clock.advance(SLOTS[0] - harness.clock.now() - timedelta(minutes=minutes_before))
    await harness.connect()
    await harness.activate()
    await harness.counterpart("привет", IntentWire(kind="unclear"))
    await harness.owner_in_chat("/envoy")
    await harness.counterpart(
        "офис в 9",
        propose(SLOTS[0].isoformat(), "office"),
        chat_username="meeting_peer",
        chat_first_name="Анна",
    )
    if legacy:
        steps = harness.pipeline.steps
        ctx = await steps.load(await harness.session())
        await steps.append(ctx, ChecklistOpened(items=("Владелец", "Собеседник")))
    return harness


async def test_owner_can_agree_another_meeting_on_the_same_day() -> None:
    harness = await agreed()
    first = await harness.session()
    harness.clock.advance(timedelta(hours=2, minutes=30))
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
    assert sum(text.startswith("Встреча согласована") for text in harness.to_owner()) == 1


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
    assert (await harness.view()).state is SessionState.AGREED
    harness.clock.advance(timedelta(minutes=30))
    await harness.run_due_jobs()
    assert not await harness.pipeline.stores.sessions.list_active()
    assert (await harness.view()).outcome is Outcome.agreed
    assert not await harness.pipeline.stores.scheduler.pending((await harness.session()).id)


async def test_agreement_and_reminder_arrive_in_main_private_chat():
    harness = await agreed()
    assert (await harness.session()).topic_id is not None
    harness.clock.advance(timedelta(hours=1))
    await harness.run_due_jobs()
    await harness.pipeline.processor.resume(await harness.session())
    await harness.run_due_jobs()
    for prefix in ("Встреча согласована", "Напоминание о встрече"):
        notices = [
            r
            for r in harness.transport.sent
            if r.message.chat_id == OWNER_USER and r.message.text.startswith(prefix)
        ]
        assert len(notices) == 1
        assert notices[0].thread_id is None
        assert notices[0].business_connection_id is None
        assert "office" in notices[0].message.text
        assert "09:00" in notices[0].message.text
        assert f"ID чата — {COUNTERPART}" in notices[0].message.text
        assert notices[0].reply_markup.buttons[0] == (
            InlineButton("@meeting_peer", url="https://t.me/meeting_peer"),
        )


async def test_nearby_meeting_reminds_only_owner_fifteen_minutes_before():
    harness = await agreed(minutes_before=20)
    harness.clock.advance(timedelta(minutes=5))
    await harness.run_due_jobs()
    assert harness.to_owner()[-1].startswith("Напоминание о встрече")
    assert harness.to_counterpart()[-1].startswith("Договорились")


@pytest.mark.parametrize("delivery", ["bot", "business", "unavailable"])
async def test_meeting_controls_are_private_and_cancel_notifies_counterpart(
    aiohttp_server, monkeypatch, delivery
):
    from uuid import UUID

    import aiohttp

    from envoy.app.miniapp import OwnerApi, sign_init_data
    from envoy.app.owner_signing import InMemoryOwnerSigningStore
    from envoy.domain.ids import AgentId
    from envoy.ports.rng import SeededRng

    harness = await agreed()
    record = await harness.session()
    mandates = harness.pipeline.stores.mandates
    api = OwnerApi(
        InMemoryOwnerSigningStore(mandates),
        mandates,
        harness.clock,
        SeededRng(4),
        "token",
        frozenset({OWNER_USER, 999}),
        agent_key=b"agent",
        agent_id=AgentId(UUID(int=9)),
        bot_id=501,
        meetings=harness.pipeline.execution.upcoming,
        cancel_meeting=harness.pipeline.processor.cancel_meeting,
        set_meeting_reminder=harness.pipeline.processor.set_meeting_reminder,
    )
    url = await aiohttp_server(api.app()) + "/miniapp/meetings"
    meeting_url = f"{url}/{record.id}"
    reminder_url = f"{meeting_url}/reminder"
    reminder_at = SLOTS[0] - timedelta(hours=1)

    def headers(uid):
        data = sign_init_data(
            {"auth_date": str(int(harness.clock.now().timestamp())), "user": f'{{"id": {uid}}}'},
            "token",
        )
        return {"Authorization": f"tma {data}"}

    async with aiohttp.ClientSession() as client:
        async with client.get(url) as res:
            assert res.status == 401
        async with client.get(url, headers=headers(999)) as res:
            assert (await res.json())["meetings"] == []
        async with client.get(url, headers=headers(OWNER_USER)) as res:
            assert res.headers["Cache-Control"] == "no-store"
            assert (await res.json())["meetings"] == [
                {
                    "id": str(record.id),
                    "start": SLOTS[0].isoformat(),
                    "end": (SLOTS[0] + timedelta(minutes=30)).isoformat(),
                    "place": "office",
                    "chat_id": COUNTERPART,
                    "username": "meeting_peer",
                    "first_name": "Анна",
                    "reminder": reminder_at.isoformat(),
                    "reminder_available": True,
                }
            ]
        await harness.counterpart("До встречи")
        async with client.get(url, headers=headers(OWNER_USER)) as res:
            [meeting] = (await res.json())["meetings"]
            assert meeting["chat_id"] == COUNTERPART
            assert "username" not in meeting
            assert meeting["first_name"] == "Анна"
        for user, code in ((999, 404), (OWNER_USER, 200)):
            async with client.patch(
                reminder_url, headers=headers(user), json={"enabled": False}
            ) as res:
                assert res.status == code
                if user == OWNER_USER:
                    assert await res.json() == {"reminder": None}
        async with client.patch(
            reminder_url, headers=headers(OWNER_USER), json={"enabled": "false"}
        ) as res:
            assert res.status == 400
        await harness.pipeline.processor.resume(record)
        async with client.get(url, headers=headers(OWNER_USER)) as res:
            [meeting] = (await res.json())["meetings"]
            assert meeting["reminder"] is None
            assert meeting["reminder_available"] is True
        async with client.patch(
            reminder_url, headers=headers(OWNER_USER), json={"enabled": True}
        ) as res:
            assert await res.json() == {"reminder": reminder_at.isoformat()}
        async with client.delete(meeting_url, headers=headers(999)) as res:
            assert res.status == 404

        attempts = []
        send = harness.transport.send_message

        async def send_cancellation(chat_id, text, **kwargs):
            if chat_id == COUNTERPART and "отменена" in text:
                connection = kwargs.get("business_connection_id")
                attempts.append(connection)
                if delivery == "unavailable" or (delivery == "business" and connection is None):
                    raise SendRejected("Chat unavailable")
            return await send(chat_id, text, **kwargs)

        monkeypatch.setattr(harness.transport, "send_message", send_cancellation)
        for code in (200, 404):
            async with client.delete(meeting_url, headers=headers(OWNER_USER)) as res:
                assert res.status == code
        assert attempts == ([None] if delivery == "bot" else [None, record.connection_id])
        async with client.get(url, headers=headers(OWNER_USER)) as res:
            assert (await res.json())["meetings"] == []
        harness.clock.advance(timedelta(hours=1))
        await harness.run_due_jobs()
        assert not any(t.startswith("Напоминание") for t in harness.to_owner())


@pytest.mark.parametrize("enabled", [False, True])
async def test_meeting_reminder_toggle_controls_delivery(enabled: bool):
    harness = await agreed()
    record = await harness.session()
    processor = harness.pipeline.processor
    scheduler = harness.pipeline.stores.scheduler
    reminder = next(
        job for job in await scheduler.pending(record.id) if job.kind == "commitment_reminder"
    )
    await processor.set_meeting_reminder(record.owner_id, record.id, False)
    if enabled:
        await processor.set_meeting_reminder(record.owner_id, record.id, True)
    harness.clock.advance(timedelta(hours=1))
    await processor.run_job(reminder)
    await harness.run_due_jobs()
    assert sum(t.startswith("Напоминание") for t in harness.to_owner()) == int(enabled)
