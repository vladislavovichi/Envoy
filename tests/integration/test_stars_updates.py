import asyncio
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

import pytest

from envoy.app.deposit_flow import DepositFlow
from envoy.app.deposit_ports import InMemoryDepositRepository
from envoy.app.payment_updates import PaymentUpdates
from envoy.domain.ids import SessionId
from envoy.domain.telegram import MessageUpdate, PaymentUpdate, PreCheckoutUpdate, SentMessage
from envoy.execution.deposit import DepositState
from envoy.payments.ports import GIFT_WARNING, Purpose
from envoy.payments.stars import StarsGiftCompensator
from tests.support.stars import stars_harness

SID = SessionId(UUID(int=900))
PAYER = 42
VICTIM = 77
PURPOSE = Purpose("Залог", GIFT_WARNING, "digital_service")


class Outbox:
    def __init__(self) -> None:
        self.messages: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **_: object) -> SentMessage:
        self.messages.append((chat_id, text))
        return SentMessage(1, chat_id, text)


@pytest.fixture
async def world(fake_bot_api):
    async with stars_harness(fake_bot_api) as stars:
        compensator = StarsGiftCompensator(stars.adapter, stars.store, stars.clock)
        flow = DepositFlow(InMemoryDepositRepository(), stars.provider, compensator, stars.clock)
        outbox = Outbox()
        updates = PaymentUpdates(flow, stars.provider, stars.adapter, outbox)
        yield stars, flow, updates, outbox


async def opened(stars, flow):
    now = stars.clock.now()
    return await flow.open(
        SID,
        PAYER,
        50,
        PURPOSE,
        payment_deadline=now + timedelta(minutes=15),
        hold_deadline=now + timedelta(days=7),
    )


async def received(stars) -> list:
    stream = stars.adapter.updates()
    items = [await asyncio.wait_for(anext(stream), 2)]
    await stream.aclose()
    return items


def checkout(record, **changes) -> PreCheckoutUpdate:
    update = PreCheckoutUpdate(1, "q1", PAYER, "XTR", 50, record.charge_id)
    return replace(update, **changes)


async def test_a_payment_travels_from_checkout_to_held_and_back(world) -> None:
    stars, flow, updates, _ = world
    record = await opened(stars, flow)
    await updates.on_pre_checkout(checkout(record))
    assert str(stars.server.pre_checkout_answers[-1]["ok"]).lower() == "true"
    stars.server.inject_successful_payment(record.charge_id)
    [paid] = await received(stars)
    assert isinstance(paid, PaymentUpdate)
    for _ in range(2):
        await updates.on_payment(paid)
    assert (await flow.get(SID, PAYER)).deposit.state is DepositState.HELD
    await flow.fulfilled(SID, PAYER)
    assert (await flow.get(SID, PAYER)).deposit.state is DepositState.REFUNDED
    assert stars.server.refunds == [paid.telegram_charge_id]


async def test_checkout_is_refused_after_the_payment_window(world) -> None:
    stars, flow, updates, _ = world
    record = await opened(stars, flow)
    stars.clock.advance(timedelta(minutes=16))
    await updates.on_pre_checkout(checkout(record))
    answer = stars.server.pre_checkout_answers[-1]
    assert str(answer["ok"]).lower() == "false"
    assert "/paysupport" in answer["error_message"]


async def test_a_payment_arriving_after_the_abort_is_returned(world) -> None:
    stars, flow, updates, _ = world
    record = await opened(stars, flow)
    await flow.abort(SID, PAYER)
    stars.server.inject_successful_payment(record.charge_id)
    [paid] = await received(stars)
    await updates.on_payment(paid)
    assert (await flow.get(SID, PAYER)).deposit.state is DepositState.REFUNDED
    assert stars.server.refunds == [paid.telegram_charge_id]


async def test_a_lost_payment_update_is_found_when_the_window_closes(world) -> None:
    stars, flow, _, _ = world
    record = await opened(stars, flow)
    stars.server.pay_invoice(record.charge_id)
    stars.clock.advance(timedelta(minutes=16))
    await flow.run_due(stars.clock.now())
    assert (await flow.get(SID, PAYER)).deposit.state is DepositState.REFUNDED
    assert len(stars.server.refunds) == 1


async def test_a_breach_keeps_the_stars_and_sends_one_gift(world) -> None:
    stars, flow, updates, _ = world
    stars.server.gifts = [{"id": "g50", "star_count": 50}]
    record = await opened(stars, flow)
    stars.server.inject_successful_payment(record.charge_id)
    [paid] = await received(stars)
    await updates.on_payment(paid)
    await flow.breached(SID, PAYER, VICTIM)
    deposit = (await flow.get(SID, PAYER)).deposit
    assert (deposit.state, deposit.compensation) == (DepositState.FORFEITED, "sent")
    assert stars.server.refunds == []
    assert [int(item["user_id"]) for item in stars.server.sent_gifts] == [VICTIM]


async def test_a_refund_made_by_the_operator_settles_the_deposit(world) -> None:
    stars, flow, updates, _ = world
    record = await opened(stars, flow)
    stars.server.inject_successful_payment(record.charge_id)
    [paid] = await received(stars)
    await updates.on_payment(paid)
    await updates.on_payment(replace(paid, refunded=True))
    assert (await flow.get(SID, PAYER)).deposit.state is DepositState.REFUNDED


@pytest.mark.parametrize("command", ["/paysupport", "/terms", "/paysupport@envoy_bot"])
async def test_payment_commands_explain_the_gift_rule(world, command: str) -> None:
    _, _, updates, outbox = world
    assert await updates.on_command(MessageUpdate(1, PAYER, PAYER, text=command))
    assert "подарок" in outbox.messages[-1][1]
    assert "Сумма залога не возвращается" in outbox.messages[-1][1]


async def test_other_messages_are_not_payment_commands(world) -> None:
    _, _, updates, outbox = world
    assert not await updates.on_command(MessageUpdate(1, PAYER, PAYER, text="привет"))
    assert not await updates.on_command(MessageUpdate(1, PAYER, PAYER, text=None))
    assert outbox.messages == []
