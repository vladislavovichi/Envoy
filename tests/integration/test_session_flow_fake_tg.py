import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from envoy.domain.events import (
    ChecklistOpened,
    Closed,
    Decided,
    Delivered,
    Escalated,
    IntentParsed,
    Outcome,
    OwnerResolved,
)
from envoy.domain.ids import SessionId, owner_for_user
from envoy.domain.offer import Offer
from envoy.domain.session import SessionState
from envoy.domain.telegram import CallbackUpdate, InlineButton
from envoy.llm.translator import (
    CounterofferChoice,
    IntentWire,
    LlmTranslator,
    MandateDraftWire,
    WireValue,
    build_meeting_mandate,
)
from envoy.mandate.compiler import compile_mandate
from envoy.telegram.ports import SendRejected
from tests.support.harness import COUNTERPART, OWNER_USER, build_harness, message_is, propose
from tests.support.mandates import PLACES, SLOTS, meeting_mandate

CONFIRMING = meeting_mandate(escalation={"always": ["accept_deal"]})
MEETING_DURATION = timedelta(minutes=30)


async def started(mandate=None, *, greet: bool = True):
    harness = build_harness()
    await harness.connect()
    await harness.activate(mandate)
    if greet:
        await harness.counterpart("привет", IntentWire(kind="unclear"))
    await harness.owner_in_chat("/envoy")
    return harness


async def test_manage_business_chat_starts_and_stops_from_private_panel() -> None:
    harness = build_harness()
    await harness.connect()
    await harness.activate()
    await harness.counterpart("привет", IntentWire(kind="unclear"))
    await harness.private(f"/start bizChat{COUNTERPART}")
    panel = harness.transport.sent[-1]
    assert panel.message.chat_id == OWNER_USER
    assert panel.business_connection_id is None

    def button_from_panel() -> InlineButton:
        record = next(
            item
            for item in harness.transport.sent
            if item.message.message_id == panel.message.message_id
        )
        assert record.reply_markup is not None
        assert record.reply_markup.rich
        button = record.reply_markup.buttons[0][0]
        assert isinstance(button, InlineButton)
        return button

    async def press(button: InlineButton, user_id: int = OWNER_USER) -> None:
        update_id = harness.update_id()
        await harness.feed(
            CallbackUpdate(
                update_id,
                str(update_id),
                user_id,
                OWNER_USER,
                panel.message.message_id,
                button.data,
            )
        )

    start = button_from_panel()
    assert start.text == "Согласовать встречу"
    await press(start, COUNTERPART)
    assert await harness.session() is None
    await press(start)
    first = await harness.session()
    assert first is not None
    await press(start)
    assert (await harness.session()).id == first.id
    stop = button_from_panel()
    assert stop.text == "Остановить согласование"
    await press(stop)
    assert (await harness.view()).state == SessionState.CLOSED
    await press(button_from_panel())
    second = await harness.session()
    assert second is not None
    assert second.id != first.id
    await press(stop)
    assert (await harness.view()).state != SessionState.CLOSED
    stop = button_from_panel()
    await harness.counterpart("можно попозже в кафе", propose(SLOTS[2].isoformat(), "cafe"))
    assert (await harness.view()).agreed is not None
    await press(stop)
    assert (await harness.view()).state != SessionState.CLOSED
    assert all("Согласование встречи" not in text for text in harness.to_counterpart())


def decided(events) -> list[Decided]:
    return [event for event in events if isinstance(event, Decided)]


async def test_acceptance_without_an_offer_asks_for_details() -> None:
    harness = await started(greet=False)
    await harness.counterpart("подходит", IntentWire(kind="accept"))
    assert "когда и где" in harness.to_counterpart()[-1].lower()
    assert (await harness.view()).agreed is None


async def test_complete_outside_proposal_receives_a_feasible_counteroffer() -> None:
    harness = await started()
    text = "Ленсовета 14, 12.12, 9;30"
    harness.llm.add(
        message_is("Ленсовета 14, 12.12, 9:30"),
        propose("2026-12-12T09:30:00+00:00", "Ленсовета 14"),
    )
    await harness.counterpart(text)
    assert harness.to_counterpart()[-1].startswith("Предлагаю")
    decision = (await harness.view()).last_decision
    assert decision.kind == "send_offer"
    start = decision.offer.values["time"]
    assert decision.offer.values["end"] == start + MEETING_DURATION
    terms = Offer(values={"time": start, "place": decision.offer.values["place"]})
    assert compile_mandate(meeting_mandate()).constraints.is_feasible(terms)


async def test_feasible_proposal_keeps_counterparts_time_and_place_with_owner_approval() -> None:
    harness = await started(CONFIRMING)
    await harness.counterpart("можно попозже в кафе", propose(SLOTS[2].isoformat(), "cafe"))

    view = await harness.view()
    assert view.pending.offer == Offer(
        values={"time": SLOTS[2], "end": SLOTS[2] + MEETING_DURATION, "place": "cafe"}
    )
    assert view.agreed is None
    assert view.own_history == ()
    await harness.callback(f"approve:{view.pending.cause}")
    assert (await harness.view()).agreed == view.pending.offer


@pytest.mark.parametrize("place", ["ГУАП", "гуап"])
async def test_meeting_keeps_the_configured_place_and_end_when_reply_gives_only_start(
    place,
) -> None:
    start = SLOTS[1]
    end = start + timedelta(minutes=45)
    mandate = build_meeting_mandate(
        MandateDraftWire(
            template="meeting",
            time_slots=[f"{start.isoformat()}/{end.isoformat()}"],
            places=["ГУАП"],
            confirm_before_agreeing=False,
        ),
        "UTC",
    )
    harness = await started(mandate)
    await harness.counterpart(
        "в 10 в гуап",
        IntentWire(
            kind="propose",
            values=[
                WireValue(issue="time", value=start.isoformat()),
                WireValue(issue="place", value=place),
            ],
        ),
    )

    assert (await harness.view()).agreed == Offer(
        values={"time": start, "end": end, "place": "ГУАП"}
    )


@pytest.mark.parametrize("choice", [2, 999, None])
async def test_model_chooses_only_available_alternatives_that_keep_the_requested_place(
    choice: int | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = await started()
    busy = (SLOTS[1], SLOTS[1] + timedelta(minutes=30))
    await harness.pipeline.stores.meeting_bookings.reserve(
        owner_for_user(OWNER_USER), SessionId(UUID(int=20)), busy
    )
    text = "В кафе в десять, если занято — после обеда"
    if choice is None:
        choose = LlmTranslator.choose_counteroffer

        async def stalled_choice(self, *args):
            await choose(self, *args)
            await asyncio.sleep(0)
            raise AssertionError("Counteroffer selection was not cancelled")

        monkeypatch.setattr("envoy.app.session_flow.COUNTEROFFER_TIMEOUT", 0)
        monkeypatch.setattr(LlmTranslator, "choose_counteroffer", stalled_choice)
    else:
        harness.llm.add(
            lambda data: json.loads(data).get("latest_reply") == text,
            CounterofferChoice(option_id=choice),
        )
    await harness.counterpart(text, propose(SLOTS[1].isoformat(), "cafe"))

    payload = json.loads(harness.llm.requests[-1].data)
    options = payload["options"]
    assert payload["latest_reply"] == text
    assert payload["history"][-1]["text"] == (
        "Когда и где вам удобно встретиться? Сколько времени выделить на встречу?"
    )
    assert all(item["terms"]["place"] == "cafe" for item in options)
    assert all(datetime.fromisoformat(item["terms"]["time"]) != busy[0] for item in options)
    compiled = compile_mandate(meeting_mandate())
    assert all(
        compiled.utility.value(
            Offer(values={"time": datetime.fromisoformat(item["terms"]["time"]), "place": "cafe"})
        )
        >= compiled.reservation
        for item in options
    )
    view = await harness.view()
    assert view.agreed is None
    selected = SLOTS[3] if choice == 2 else SLOTS[0]
    assert view.last_outgoing.values == {
        "time": selected,
        "end": selected + MEETING_DURATION,
        "place": "cafe",
    }
    assert "Предложенное время не подходит" in harness.to_counterpart()[-1]


async def test_outside_place_keeps_time_and_decline_moves_to_a_new_option() -> None:
    harness = await started()
    await harness.counterpart(
        "в парке за городом в 11", propose(SLOTS[2].isoformat(), "за городом")
    )
    first = (await harness.view()).last_outgoing
    assert first.values["time"] == SLOTS[2]
    assert "Предложенное место не подходит" in harness.to_counterpart()[-1]

    await harness.counterpart(
        "Не могу в это время, есть другие варианты?",
        IntentWire(kind="decline_offer", declined=["time"]),
    )
    view = await harness.view()
    payload = json.loads(harness.llm.requests[-1].data)
    assert first.model_dump(mode="json")["values"] not in [
        item["terms"] for item in payload["options"]
    ]
    assert view.state is SessionState.NEGOTIATING
    assert view.last_outgoing.values["time"] != first.values["time"]
    assert view.last_outgoing.values["place"] == first.values["place"]


async def test_contextual_correction_keeps_details_from_the_delivered_offer() -> None:
    harness = await started(greet=False)
    await harness.counterpart("за городом", propose(SLOTS[0].isoformat(), "за городом"))
    offered = (await harness.view()).last_outgoing
    assert offered is not None
    await harness.counterpart(
        "да, но на час позже",
        IntentWire(
            kind="propose",
            base="active_offer",
            values=[WireValue(issue="time", value=SLOTS[1].isoformat())],
        ),
    )
    payload = json.loads(harness.llm.requests[-1].data)
    assert payload["active_offer"] == offered.model_dump(mode="json")["values"]
    assert payload["last_question"] is None
    assert payload["history"][-2:] == [
        {"speaker": "counterpart", "text": "за городом"},
        {"speaker": "envoy", "text": harness.to_counterpart()[-2]},
    ]
    assert (await harness.view()).last_incoming == Offer(
        values={
            "time": SLOTS[1],
            "end": SLOTS[1] + MEETING_DURATION,
            "place": offered.values["place"],
        }
    )


async def test_acceptance_cannot_target_an_offer_sent_while_processing_the_reply(
    monkeypatch,
) -> None:
    harness = await started(greet=False)
    send = harness.transport.send_message

    async def unavailable(chat_id, text, **kwargs):
        if text.startswith("Предлагаю"):
            raise SendRejected("Temporary failure")
        return await send(chat_id, text, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(harness.transport, "send_message", unavailable)
        await harness.counterpart("за городом", propose(SLOTS[0].isoformat(), "за городом"))
    assert (await harness.view()).undelivered

    await harness.counterpart("да", IntentWire(kind="accept"))
    payload = json.loads(harness.llm.requests[-1].data)
    assert payload["active_offer"] is None
    assert any(text.startswith("Предлагаю") for text in harness.to_counterpart())
    assert (await harness.view()).agreed is None


async def test_history_is_bounded_and_starts_fresh_after_stop() -> None:
    harness = await started(greet=False)
    for index in range(7):
        place = f"кафе {index}"
        await harness.counterpart(
            place, IntentWire(kind="propose", values=[WireValue(issue="place", value=place)])
        )
    await harness.counterpart("спасибо", IntentWire(kind="off_topic"))
    payload = json.loads(harness.llm.requests[-1].data)
    assert payload["partial"] == {"place": "кафе 6"}
    assert payload["last_question"] == harness.to_counterpart()[-1]
    assert len(payload["history"]) == 12
    assert payload["history"][0] == {"speaker": "counterpart", "text": "кафе 1"}

    await harness.owner_in_chat("/stop")
    await harness.counterpart("вне переговоров")
    await harness.owner_in_chat("/envoy")
    await harness.counterpart("привет", IntentWire(kind="unclear"))
    fresh = json.loads(harness.llm.requests[-1].data)
    assert fresh["history"] == [{"speaker": "envoy", "text": fresh["last_question"]}]
    assert "partial" not in fresh


async def test_unrelated_message_does_not_repeat_the_meeting_question() -> None:
    harness = await started()
    await harness.counterpart(
        "в кафе", IntentWire(kind="propose", values=[WireValue(issue="place", value="cafe")])
    )
    before = harness.to_counterpart()
    await harness.counterpart("всё, я ушла учить карту", IntentWire(kind="off_topic"))
    assert harness.to_counterpart() == before
    assert (await harness.view()).partial == {"place": "cafe"}


async def test_open_asks_without_disclosing_mandate() -> None:
    harness = await started()
    texts = harness.to_counterpart()
    assert "ИИ-агент" in texts[0]
    assert len(texts) == 2
    assert "когда и где" in texts[1].lower()
    assert all("office" not in text for text in texts)
    view = await harness.view()
    assert view.state is SessionState.NEGOTIATING
    assert view.disclosed
    assert view.last_outgoing is None
    assert view.round == 0
    assert any("https://t.me/envoy_bot/1000" in text for text in harness.to_owner())


async def test_all_slots_expired_only_notifies_owner() -> None:
    harness = build_harness()
    await harness.connect()
    await harness.activate()
    harness.clock.advance(SLOTS[-1] - harness.clock.now())
    await harness.counterpart("привет")
    await harness.owner_in_chat("/envoy")
    assert await harness.session() is None
    assert not harness.to_counterpart()
    assert "новое время" in harness.to_owner()[-1]


async def test_expired_proposal_and_late_agreement_get_future_alternatives() -> None:
    harness = await started()
    harness.clock.advance(SLOTS[0] - harness.clock.now())
    await harness.counterpart("в офисе в девять", propose(SLOTS[0].isoformat(), "office"))
    assert (await harness.view()).last_outgoing.values["time"] == SLOTS[1]
    harness.clock.advance(timedelta(hours=1))
    await harness.counterpart("да", IntentWire(kind="accept"))
    view = await harness.view()
    assert view.agreed is None
    assert view.last_outgoing.values["time"] == SLOTS[2]


async def test_owner_cannot_confirm_after_meeting_start() -> None:
    harness = await started(CONFIRMING)
    harness.clock.advance(SLOTS[0] - harness.clock.now() - timedelta(minutes=5))
    await harness.counterpart("в офисе в девять", propose(SLOTS[0].isoformat(), "office"))
    cause = (await harness.view()).pending.cause
    harness.clock.advance(timedelta(minutes=5))
    await harness.callback(f"approve:{cause}")
    assert (await harness.view()).agreed is None
    assert not any(text.startswith("Договорились") for text in harness.to_counterpart())
    assert "истекло" in harness.transport.callback_answers[-1][1]


async def test_restart_closes_negotiation_when_all_slots_have_passed() -> None:
    harness = await started()
    before = harness.to_counterpart()
    harness.clock.advance(SLOTS[-1] - harness.clock.now())
    await harness.pipeline.processor.resume(await harness.session())
    assert (await harness.view()).outcome is Outcome.expired
    assert harness.to_counterpart() == before
    assert "новое время" in harness.to_owner()[-1]


async def test_redelivered_update_produces_single_reply() -> None:
    harness = await started()
    update = await harness.counterpart("давай в кафе", propose(SLOTS[0].isoformat(), "cafe"))
    before = len(harness.to_counterpart())
    await harness.feed(update)
    await harness.feed(update)
    assert len(harness.to_counterpart()) == before
    assert len(harness.llm.requests) == 1


async def test_edited_message_is_ignored() -> None:
    harness = await started()
    before = len(harness.to_counterpart())
    await harness.counterpart("правка", IntentWire(kind="reject"), edited=True)
    assert len(harness.to_counterpart()) == before
    assert harness.llm.requests == []


async def test_reply_parked_when_window_closed_and_sent_once_after_reopen() -> None:
    harness = await started(greet=False)
    view = await harness.view()
    assert not view.disclosed
    assert harness.to_counterpart() == []
    assert any("новое сообщение" in text for text in harness.to_owner())
    assert all("больше суток" not in text for text in harness.to_owner())
    assert any(isinstance(event, Escalated) for event in await harness.events())
    await harness.counterpart("я тут", propose(SLOTS[1].isoformat(), "cafe"))
    texts = harness.to_counterpart()
    assert "ИИ-агент" in texts[0]
    assert len(texts) == 2
    view = await harness.view()
    assert view.undelivered == ()


async def test_date_place_and_hour_in_separate_replies_complete_one_offer() -> None:
    slot = datetime(2026, 12, 12, 19, tzinfo=UTC)
    place = "Галстяна 1"
    mandate = meeting_mandate(
        issues=[
            {"id": "time", "kind": "datetime", "choices": [slot.isoformat()]},
            {"id": "place", "kind": "place", "choices": [place]},
        ],
        hard_constraints=[],
    )
    harness = await started(mandate, greet=False)
    await harness.counterpart("Подходит", IntentWire(kind="accept"))
    for text, issue, value, missing in [
        ("В субботу 12.12", "time", "2026-12-12", ("time", "place")),
        (place, "place", place, ("time",)),
        ("19:00", "time", "19:00", ()),
    ]:
        await harness.counterpart(
            text, IntentWire(kind="propose", values=[WireValue(issue=issue, value=value)])
        )
        if missing:
            view = await harness.view()
            assert view.last_decision.missing == missing
            assert view.clarifications == 0
            where = " и где" if "place" in missing else ""
            assert harness.to_counterpart()[-1] == f"Во сколько{where} вам удобно встретиться?"
    assert "Сколько времени" in harness.to_counterpart()[-1]
    await harness.counterpart("30 минут")
    view = await harness.view()
    assert view.last_incoming == Offer(
        values={"time": slot, "end": slot + MEETING_DURATION, "place": place}
    )
    assert view.partial == {}
    assert not any("трижды" in text for text in harness.to_owner())


@pytest.mark.parametrize("clock_text", ["12:00", "в 12:00", "в 12 дня хочу"])
async def test_short_weekday_and_clock_replies_keep_meeting_details(clock_text: str) -> None:
    slot = datetime(2026, 12, 2, 12, tzinfo=UTC)
    place = "Галстяна 1"
    mandate = meeting_mandate(
        issues=[
            {"id": "time", "kind": "datetime", "choices": [slot.isoformat()]},
            {"id": "place", "kind": "place", "choices": [place]},
        ],
        hard_constraints=[],
    )
    harness = await started(mandate, greet=False)
    await harness.counterpart("бебебе", IntentWire(kind="unclear"))
    await harness.counterpart("Среда", IntentWire(kind="unclear"))
    assert (await harness.view()).partial == {"time": "2026-12-02"}
    assert harness.to_counterpart()[-1] == "Во сколько и где вам удобно встретиться?"

    await harness.counterpart(
        place, IntentWire(kind="propose", values=[WireValue(issue="place", value=place)])
    )
    assert (await harness.view()).partial == {"time": "2026-12-02", "place": place}
    assert harness.to_counterpart()[-1] == "Во сколько вам удобно встретиться?"

    await harness.counterpart(clock_text, IntentWire(kind="unclear"))
    await harness.counterpart("30")
    assert (await harness.view()).last_incoming == Offer(
        values={"time": slot, "end": slot + MEETING_DURATION, "place": place}
    )


async def test_offer_parked_after_24h_and_flushed_once() -> None:
    slot = SLOTS[1] + timedelta(days=1)
    harness = await started(
        meeting_mandate(
            issues=[
                {"id": "time", "kind": "datetime", "choices": [slot.isoformat()]},
                {"id": "place", "kind": "place", "choices": list(PLACES)},
            ]
        )
    )
    harness.clock.advance(timedelta(hours=25))
    await harness.pipeline.session_flow.flush_undelivered(await harness.session())
    record = await harness.session()
    ctx = await harness.pipeline.steps.load(record)
    from envoy.security.authorizer import Action

    await harness.pipeline.session_flow._act(
        ctx, 555, Action("send_offer", Offer(values={"time": slot, "place": "office"}))
    )
    view = await harness.view()
    assert [decision.cause for decision in view.undelivered] == [555]
    before = len(harness.to_counterpart())
    await harness.counterpart("ау", IntentWire(kind="unclear", missing=["time"]))
    assert len(harness.to_counterpart()) == before + 2
    await harness.pipeline.session_flow.flush_undelivered(record)
    assert len(harness.to_counterpart()) == before + 2


async def test_counter_offers_never_leave_mandate() -> None:
    harness = await started()
    compiled = compile_mandate(meeting_mandate())
    for index, place in enumerate(["station", "park", "cafe", "station"]):
        await harness.counterpart(f"вариант {index}", propose(SLOTS[7].isoformat(), place))
    for decision in decided(await harness.events()):
        if decision.offer is not None and decision.verdict == "allow":
            start = decision.offer.values["time"]
            assert decision.offer.values["end"] == start + MEETING_DURATION
            terms = Offer(values={"time": start, "place": decision.offer.values["place"]})
            assert compiled.constraints.is_feasible(terms)
            assert compiled.utility.value(terms) >= compiled.reservation


async def test_counterpart_proposal_agrees_without_shared_checklist() -> None:
    harness = await started()
    await harness.counterpart("в офисе в девять", propose(SLOTS[0].isoformat(), "office"))
    view = await harness.view()
    assert view.state is SessionState.AGREED
    assert harness.to_counterpart()[-1].startswith("Договорились")
    assert not harness.transport.checklists
    assert not any(isinstance(event, ChecklistOpened) for event in await harness.events())


async def test_agreement_supersedes_an_undelivered_counteroffer(monkeypatch) -> None:
    harness = await started()
    send = harness.transport.send_message

    async def unavailable(chat_id, text, **kwargs):
        if text.startswith("Предлагаю"):
            raise SendRejected("Temporary failure")
        return await send(chat_id, text, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(harness.transport, "send_message", unavailable)
        await harness.counterpart("за городом", propose(SLOTS[0].isoformat(), "за городом"))
        assert (await harness.view()).undelivered
        await harness.counterpart("в офисе", propose(SLOTS[0].isoformat(), "office"))

    view = await harness.view()
    assert view.state is SessionState.AGREED
    assert view.undelivered == ()
    before = harness.to_counterpart()
    assert before[-1].startswith("Договорились")
    requests = len(harness.llm.requests)
    events = await harness.events()
    await harness.counterpart("после согласования")
    await harness.owner_in_chat("/invite")
    assert harness.to_counterpart() == before
    assert len(harness.llm.requests) == requests
    assert await harness.events() == events


async def test_approve_executes_accept_once_on_double_click() -> None:
    harness = await started(CONFIRMING)
    await harness.counterpart("в офисе в девять", propose(SLOTS[0].isoformat(), "office"))
    view = await harness.view()
    assert view.state is SessionState.PENDING_OWNER
    cause = view.pending.cause
    card = next(record for record in harness.transport.sent if record.reply_markup is not None)
    assert card.message.text.startswith("Подтверждение встречи")
    assert card.thread_id == 1000
    await harness.callback(f"approve:{cause}")
    await harness.callback(f"approve:{cause}")
    accepts = [text for text in harness.to_counterpart() if text.startswith("Договорились")]
    assert len(accepts) == 1
    assert not harness.transport.checklists
    assert harness.transport.callback_answers[-1][1] == "Решение уже не требуется"
    assert (await harness.view()).state is SessionState.AGREED


async def test_late_callback_after_timeout_is_rejected_without_action() -> None:
    harness = await started(CONFIRMING)
    await harness.counterpart("в офисе в девять", propose(SLOTS[0].isoformat(), "office"))
    cause = (await harness.view()).pending.cause
    harness.clock.advance(timedelta(hours=2))
    await harness.run_due_jobs()
    view = await harness.view()
    assert view.state is SessionState.CLOSED
    assert view.outcome is Outcome.expired
    await harness.callback(f"approve:{cause}")
    assert not any(text.startswith("Договорились") for text in harness.to_counterpart())
    assert harness.transport.checklists == []


async def test_callback_from_non_owner_ignored() -> None:
    harness = await started(CONFIRMING)
    await harness.counterpart("в офисе в девять", propose(SLOTS[0].isoformat(), "office"))
    cause = (await harness.view()).pending.cause
    await harness.callback(f"approve:{cause}", user_id=COUNTERPART)
    assert (await harness.view()).state is SessionState.PENDING_OWNER
    assert len(harness.transport.callback_answers) == 1


async def test_decline_rejects_and_closes() -> None:
    harness = await started(CONFIRMING)
    await harness.counterpart("в офисе в девять", propose(SLOTS[0].isoformat(), "office"))
    cause = (await harness.view()).pending.cause
    await harness.callback(f"decline:{cause}")
    events = await harness.events()
    assert OwnerResolved(cause=cause, resolution="declined") in events
    view = await harness.view()
    assert view.state is SessionState.CLOSED
    assert view.outcome is Outcome.rejected
    assert "согласовать встречу не удалось" in harness.to_counterpart()[-1]


async def test_escalation_timeout_job_denies_and_closes_expired() -> None:
    harness = await started(CONFIRMING)
    await harness.counterpart("в офисе в девять", propose(SLOTS[0].isoformat(), "office"))
    harness.clock.advance(timedelta(minutes=59))
    await harness.run_due_jobs()
    assert (await harness.view()).state is SessionState.PENDING_OWNER
    harness.clock.advance(timedelta(minutes=2))
    await harness.run_due_jobs()
    events = await harness.events()
    assert any(
        isinstance(event, OwnerResolved) and event.resolution == "timeout" for event in events
    )
    assert isinstance(events[-1], Closed)
    assert events[-1].outcome is Outcome.expired
    assert await harness.pipeline.stores.scheduler.pending((await harness.session()).id) == []


async def test_session_deadline_closes_negotiation() -> None:
    harness = await started()
    harness.clock.advance(timedelta(days=2, minutes=1))
    await harness.run_due_jobs()
    view = await harness.view()
    assert (view.state, view.outcome) == (SessionState.CLOSED, Outcome.expired)


async def test_counterpart_reject_closes_rejected() -> None:
    harness = await started()
    await harness.counterpart("нет, не надо", IntentWire(kind="reject"))
    view = await harness.view()
    assert (view.state, view.outcome) == (SessionState.CLOSED, Outcome.rejected)
    assert await harness.pipeline.stores.sessions.list_active() == []


async def test_messages_after_close_are_ignored() -> None:
    harness = await started()
    await harness.counterpart("нет", IntentWire(kind="reject"))
    before = len(harness.to_counterpart())
    await harness.counterpart("а может да", IntentWire(kind="accept"))
    assert len(harness.to_counterpart()) == before


@pytest.mark.parametrize("place", [PLACES[0], "за городом"])
async def test_journal_entries_verify(place: str) -> None:
    from envoy.journal.verifier import JournalVerifier
    from tests.support.journal import AGENT

    harness = await started()
    await harness.counterpart("предложение", propose(SLOTS[0].isoformat(), place))
    record = await harness.session()
    entries = await harness.journal_store.read(record.id)
    JournalVerifier().verify(entries, {AGENT: harness.signing_key.public()})
    assert len([event for event in await harness.events() if isinstance(event, Delivered)]) >= 2
    assert OWNER_USER == record.owner_chat_id
    assert not any(isinstance(event, ChecklistOpened) for event in await harness.events())
    assert ((await harness.view()).agreed is not None) == (place == "office")


@pytest.mark.parametrize("stop", [True, False])
async def test_business_text_only_during_negotiation(stop):
    from structlog.testing import capture_logs

    from envoy.app.runtime import Runtime

    harness = build_harness()
    await harness.connect()
    await harness.activate()
    offer = "в офисе в девять"
    harness.llm.add(message_is(offer), propose(SLOTS[0].isoformat(), "office"))

    class Source:
        async def updates(self):
            for _ in range(25):
                yield harness.business(COUNTERPART, "до начала")
                yield harness.business(OWNER_USER, "личная переписка")
            yield harness.business(OWNER_USER, "/envoy")
            yield harness.business(COUNTERPART, "другой чат", chat_id=99999)
            if stop:
                yield harness.business(OWNER_USER, "/stop")
            else:
                yield harness.business(COUNTERPART, offer)
            yield harness.business(COUNTERPART, "после завершения")

    runtime = Runtime(Source(), harness.pipeline.processor, None, None, harness.clock)
    with capture_logs() as logs:
        await runtime._updates()
    assert not any(row["event"] == "update_failed" for row in logs)
    processed = [row for row in logs if row["event"] == "update_processed"]
    assert {row["outcome"] for row in processed} >= {"handled", "dropped"}
    assert all(row["duration_ms"] >= 0 for row in processed)
    assert any(
        row["event"] == "business_message_routed" and row["reason"] == "no_active_session"
        for row in logs
    )
    messages = [row["message"] for row in logs if row["event"] == "user_message_received"]
    assert messages == ([] if stop else [offer])
    assert len(harness.llm.requests) == (0 if stop else 1)
    for private in ("до начала", "личная переписка", "другой чат", "после завершения"):
        assert private not in str(logs)
        assert all(private not in request.data for request in harness.llm.requests)
    if stop:
        assert not await harness.pipeline.stores.sessions.list_active()
    else:
        assert (await harness.view()).agreed is not None


async def test_stop_interrupts_model_and_discards_older_queued_messages(monkeypatch):
    import asyncio

    from envoy.app.runtime import Runtime

    harness = await started()
    record = await harness.session()
    before = harness.to_counterpart()
    model_started = asyncio.Event()
    model_cancelled = asyncio.Event()

    async def complete(*args, **kwargs):
        model_started.set()
        try:
            await asyncio.Future()
        finally:
            model_cancelled.set()

    monkeypatch.setattr(harness.llm, "complete", complete)

    class Source:
        async def updates(self):
            yield harness.business(COUNTERPART, "предложение")
            await model_started.wait()
            yield harness.business(COUNTERPART, "/stop")
            yield harness.business(OWNER_USER, "/envoy")
            yield harness.business(OWNER_USER, "/stop")

    runtime = Runtime(Source(), harness.pipeline.processor, None, None, harness.clock)
    async with asyncio.timeout(3):
        await runtime._updates()

    assert model_cancelled.is_set()
    assert harness.to_counterpart() == before
    assert (await harness.events())[-1] == Closed(outcome=Outcome.rejected, reason="owner_stopped")
    assert not await harness.pipeline.stores.scheduler.pending(record.id)
    assert not await harness.pipeline.stores.sessions.list_active()

    await harness.owner_in_chat("/envoy")
    assert (await harness.session()).id != record.id


async def test_durable_runtime_retries_in_order_and_acknowledges_after_processing(
    fake_bot_api, monkeypatch
):
    import asyncio

    from envoy.app.runtime import Runtime
    from envoy.telegram.adapter import AiogramAdapter
    from envoy.telegram.inbox import MemoryUpdateInbox
    from envoy.telegram.outbound import TransientSendError

    harness = await started()
    record = await harness.session()
    processor = harness.pipeline.processor
    permanent_recorded = asyncio.Event()
    last_completed = asyncio.Event()

    class Inbox(MemoryUpdateInbox):
        async def fail(self, bot_id, entry, failure, retry_at):
            await super().fail(bot_id, entry, failure, retry_at)
            if entry.update.update_id == 202:
                permanent_recorded.set()

        async def complete(self, bot_id, entry, *, supersede=False):
            await super().complete(bot_id, entry, supersede=supersede)
            if entry.update.update_id == 201:
                last_completed.set()

    inbox = Inbox()
    adapter = AiogramAdapter("123456:TEST", fake_bot_api.base_url, inbox)
    calls = []
    first_failed = asyncio.Event()
    release_first = asyncio.Event()
    second_started = asyncio.Event()

    async def process(update, admission=None):
        calls.append(update.update_id)
        if update.update_id == 200:
            if calls == [200]:
                first_failed.set()
                raise TransientSendError("transient application failure")
            await release_first.wait()
        elif update.update_id == 202:
            raise ValueError("permanent failure")
        elif update.update_id == 201:
            second_started.set()

    monkeypatch.setattr(processor, "process", process)
    for update_id in (200, 201, 202, 203):
        fake_bot_api.inject_business_message(
            record.connection_id,
            record.counterpart_chat_id if update_id < 202 else 700 + update_id,
            COUNTERPART,
            "reply",
            update_id=update_id,
        )

    runtime = Runtime(adapter, processor, None, None, harness.clock)
    task = asyncio.create_task(runtime._updates())
    try:
        async with asyncio.timeout(8):
            await first_failed.wait()
            await permanent_recorded.wait()
            assert await inbox.terminal(123456) == [(202, 1, "ValueError")]
            assert calls[:2] == [200, 202]
            assert not second_started.is_set()
            release_first.set()
            await second_started.wait()
            await last_completed.wait()
            assert calls == [200, 202, 203, 200, 201]
            assert await inbox.pending(123456, 0) == []
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await adapter.close()


async def test_durable_runtime_stop_cancels_older_work_and_allows_later_commands(
    fake_bot_api, monkeypatch, mocker
):
    import asyncio

    from envoy.app.runtime import Runtime
    from envoy.telegram.adapter import AiogramAdapter
    from envoy.telegram.inbox import MemoryUpdateInbox

    harness = await started()
    record = await harness.session()
    model_started = asyncio.Event()
    model_cancelled = asyncio.Event()
    reopened = asyncio.Event()

    class Inbox(MemoryUpdateInbox):
        async def complete(self, bot_id, entry, *, supersede=False):
            await super().complete(bot_id, entry, supersede=supersede)
            if entry.update.update_id == 502 and not supersede:
                reopened.set()

    async def blocked_model(*args, **kwargs):
        model_started.set()
        try:
            await asyncio.Future()
        finally:
            model_cancelled.set()

    def inject(user, message, update_id):
        fake_bot_api.inject_business_message(
            record.connection_id, record.counterpart_chat_id, user, message, update_id=update_id
        )

    monkeypatch.setattr(harness.llm, "complete", blocked_model)
    process = mocker.spy(harness.pipeline.processor, "process")
    inbox = Inbox()
    adapter = AiogramAdapter("123456:TEST", fake_bot_api.base_url, inbox)
    runtime = Runtime(adapter, harness.pipeline.processor, None, None, harness.clock)
    inject(COUNTERPART, "предложение", 300)
    task = asyncio.create_task(runtime._updates())
    try:
        async with asyncio.timeout(5):
            await model_started.wait()
            for update_id in range(301, 501):
                inject(OWNER_USER, "/envoy", update_id)
            inject(OWNER_USER, "/stop", 501)
            inject(OWNER_USER, "/envoy", 502)
            await reopened.wait()

        assert model_cancelled.is_set()
        original_events = await harness.pipeline.stores.journal.events(record.id)
        assert original_events[-1] == Closed(outcome=Outcome.rejected, reason="owner_stopped")
        assert [call.args[0].update_id for call in process.call_args_list] == [300, 501, 502]
        assert (await harness.session()).id != record.id
        assert await inbox.pending(123456, 0) == []
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await adapter.close()


async def test_declined_time_is_not_reintroduced_after_a_place_refusal() -> None:
    harness = await started()
    await harness.counterpart("за городом", propose(SLOTS[0].isoformat(), "за городом"))
    first = (await harness.view()).last_outgoing
    assert first is not None
    await harness.counterpart(
        "это время не подходит", IntentWire(kind="decline_offer", declined=["time"])
    )
    second = (await harness.view()).last_outgoing
    assert second is not None
    assert second.values["time"] != first.values["time"]
    await harness.counterpart(
        "это место не подходит", IntentWire(kind="decline_offer", declined=["place"])
    )
    third = (await harness.view()).last_outgoing
    assert third is not None
    assert third.values["time"] != first.values["time"]
    assert third.values["place"] != second.values["place"]


@pytest.mark.parametrize("interrupt_after", [None, Delivered, IntentParsed])
@pytest.mark.parametrize(("accept", "prior"), [(False, False), (True, False), (True, True)])
async def test_reply_cannot_target_an_offer_delivered_while_processing_reply(
    monkeypatch, interrupt_after, accept: bool, prior: bool
) -> None:
    harness = await started(greet=False)
    if prior:
        await harness.counterpart("на вокзале", propose(SLOTS[2].isoformat(), "station"))
    visible = (await harness.view()).last_outgoing
    assert (visible is not None) == prior
    send = harness.transport.send_message

    async def unavailable(chat_id, text, **kwargs):
        if text.startswith("Предлагаю"):
            raise SendRejected("Temporary failure")
        return await send(chat_id, text, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(harness.transport, "send_message", unavailable)
        await harness.counterpart("за городом", propose(SLOTS[0].isoformat(), "за городом"))
    assert (await harness.view()).undelivered
    text = "да" if accept else "это место не подходит"
    wire = (
        IntentWire(kind="accept")
        if accept
        else IntentWire(kind="decline_offer", declined=["place"])
    )
    harness.llm.add(message_is(text), wire)
    update = harness.business(COUNTERPART, text)
    if interrupt_after is not None:
        append = harness.pipeline.steps.append

        async def crash_after_append(ctx, event):
            result = await append(ctx, event)
            if isinstance(event, interrupt_after):
                raise RuntimeError("Interrupted after append")
            return result

        with monkeypatch.context() as patch:
            patch.setattr(harness.pipeline.steps, "append", crash_after_append)
            with pytest.raises(RuntimeError, match="Interrupted after append"):
                await harness.feed(update)
    await harness.feed(update)

    parsed = [event for event in await harness.events() if isinstance(event, IntentParsed)][-1]
    if not accept:
        assert parsed.declined_offer == Offer(values={})
    assert (await harness.view()).agreed == visible
    if not prior:
        assert (await harness.view()).last_decision.kind == "ask_clarification"


async def test_correction_while_owner_is_deciding_requires_new_consent() -> None:
    harness = await started(CONFIRMING)
    await harness.counterpart("в офисе в девять", propose(SLOTS[0].isoformat(), "office"))
    original = (await harness.view()).pending
    harness.clock.advance(timedelta(minutes=10))
    await harness.counterpart("на час позже")
    changed = (await harness.view()).pending
    assert changed.cause != original.cause
    assert changed.offer.values == {
        "time": SLOTS[1],
        "end": SLOTS[1] + MEETING_DURATION,
        "place": "office",
    }
    await harness.callback(f"approve:{original.cause}")
    assert harness.transport.callback_answers[-1][1] == "Решение уже не требуется"
    harness.clock.advance(timedelta(minutes=51))
    await harness.run_due_jobs()
    assert (await harness.view()).pending == changed
    await harness.callback(f"approve:{changed.cause}")
    assert (await harness.view()).agreed == changed.offer


async def test_unrelated_reply_and_repeat_do_not_renew_owner_confirmation() -> None:
    harness = await started(CONFIRMING)
    await harness.counterpart("в офисе в девять", propose(SLOTS[0].isoformat(), "office"))
    original = (await harness.view()).pending
    for text, wire in [
        ("спасибо", IntentWire(kind="off_topic")),
        ("согласен", None),
        ("в 9:00", None),
    ]:
        await harness.counterpart(text, wire)
        assert (await harness.view()).pending == original


async def test_pending_time_refusal_keeps_place_and_retires_text_buttons() -> None:
    harness = await started(CONFIRMING)
    await harness.counterpart("в офисе в девять", propose(SLOTS[0].isoformat(), "office"))
    await harness.counterpart("Другое время")
    view = await harness.view()
    assert view.pending is None
    assert view.last_outgoing.values["time"] != SLOTS[0]
    assert view.last_outgoing.values["place"] == "office"
    card = next(
        record for record in harness.transport.sent if "предложение устарело" in record.message.text
    )
    assert card.reply_markup is None


async def test_calendar_outage_during_correction_retires_old_approval(mocker) -> None:
    from envoy.app.personal_calendar import CalendarUnavailable

    calendar = mocker.AsyncMock()
    calendar.busy.return_value = set()
    links = mocker.AsyncMock()
    links.get.return_value = calendar
    harness = build_harness(calendar_links=links)
    await harness.connect()
    await harness.activate(CONFIRMING)
    await harness.counterpart("привет", IntentWire(kind="unclear"))
    await harness.owner_in_chat("/envoy")
    await harness.counterpart("в офисе в девять", propose(SLOTS[0].isoformat(), "office"))
    original = (await harness.view()).pending
    calendar.busy.side_effect = CalendarUnavailable
    await harness.counterpart("на час позже")
    calendar.busy.side_effect = None
    await harness.callback(f"approve:{original.cause}")
    assert (await harness.view()).pending is None
    assert (await harness.view()).agreed is None
    assert harness.transport.callback_answers[-1][1] == "Решение уже не требуется"


async def test_unreadable_reply_prevents_stale_approval() -> None:
    harness = await started(CONFIRMING)
    await harness.counterpart("в офисе в девять", propose(SLOTS[0].isoformat(), "office"))
    original = (await harness.view()).pending
    await harness.counterpart("не уверен, перенесём?")
    await harness.callback(f"approve:{original.cause}")
    assert (await harness.view()).state is SessionState.NEGOTIATING
    assert (await harness.view()).agreed is None
    assert any("не удалось разобрать" in text for text in harness.to_owner())


async def test_explicit_cancellation_does_not_depend_on_language_model() -> None:
    harness = await started(CONFIRMING)
    await harness.counterpart("в офисе в девять", propose(SLOTS[0].isoformat(), "office"))
    before = len(harness.llm.requests)
    await harness.counterpart("Встреча больше не нужна.")
    assert len(harness.llm.requests) == before
    assert (await harness.view()).outcome is Outcome.rejected


@pytest.mark.parametrize("peer", ["0", "99999999999999999999999"])
async def test_invalid_business_peer_acknowledged_without_opening_panel(peer: str) -> None:
    harness = build_harness()
    await harness.connect()
    count = len(harness.transport.sent)
    identity = harness.update_id()
    await harness.feed(
        CallbackUpdate(identity, "invalid", OWNER_USER, OWNER_USER, 1, f"bizchat:start:{peer}:")
    )
    assert harness.transport.callback_answers[-1][0] == "invalid"
    assert len(harness.transport.sent) == count
