import asyncio
from dataclasses import replace
from hashlib import sha256

import pytest

from envoy.domain.telegram import PaymentUpdate, PreCheckoutUpdate
from envoy.payments.ports import (
    GIFT_WARNING,
    ChargeStatus,
    InvalidCharge,
    Purpose,
    UnsupportedOperation,
    charge_id_for,
)
from envoy.payments.stars import GIFT_TEXT, PreCheckout, StarsGiftCompensator
from envoy.payments.stars_api import StarsRejected, StarsUnavailable
from tests.support.stars import STARS_NOW, stars_harness

PURPOSE = Purpose("Залог за бронирование", GIFT_WARNING, "digital_service")


def key(name: str) -> bytes:
    return sha256(name.encode()).digest()


@pytest.fixture
async def stars(fake_bot_api):
    async with stars_harness(fake_bot_api) as harness:
        yield harness


async def charge(stars, amount: int = 50) -> str:
    return (await stars.provider.create_charge(key("a"), 42, amount, PURPOSE)).id


def checkout(charge_id: str, **changes) -> PreCheckout:
    values = {"user_id": 42, "currency": "XTR", "amount": 50, "payload": charge_id, **changes}
    return PreCheckout(**values)


async def test_the_invoice_is_in_stars_and_carries_the_gift_warning(stars) -> None:
    charge_id = await charge(stars)
    sent = [call.params for call in stars.server.calls if call.method == "sendInvoice"]
    assert len(sent) == 1
    assert sent[0]["currency"] == "XTR"
    assert sent[0].get("provider_token", "") == ""
    assert sent[0]["payload"] == charge_id
    assert "подарок" in sent[0]["description"]
    assert "Сумма залога не возвращается" in sent[0]["description"]


async def test_an_invoice_without_the_warning_is_never_sent(stars) -> None:
    silent = Purpose("Залог", "Просто залог.", "digital_service")
    with pytest.raises(InvalidCharge):
        await stars.provider.create_charge(key("a"), 42, 50, silent)
    assert not [call for call in stars.server.calls if call.method == "sendInvoice"]


async def test_stars_refuses_physical_goods(stars) -> None:
    physical = Purpose("Залог", GIFT_WARNING, "physical_goods")
    with pytest.raises(UnsupportedOperation):
        await stars.provider.create_charge(key("a"), 42, 50, physical)


@pytest.mark.parametrize(
    "changes",
    [{"user_id": 43}, {"amount": 49}, {"currency": "RUB"}, {"payload": "f" * 64}],
)
async def test_checkout_is_refused_when_it_does_not_match(stars, changes) -> None:
    charge_id = await charge(stars)
    assert await stars.provider.matches(checkout(charge_id))
    assert not await stars.provider.matches(checkout(charge_id, **changes))


async def test_checkout_is_refused_once_the_charge_is_paid(stars) -> None:
    charge_id = await charge(stars)
    await stars.pay(charge_id)
    assert not await stars.provider.matches(checkout(charge_id))


async def test_status_finds_a_payment_whose_update_was_lost(stars) -> None:
    charge_id = await charge(stars)
    assert await stars.provider.get_status(charge_id) is ChargeStatus.pending
    stars.server.pay_invoice(charge_id)
    assert await stars.provider.get_status(charge_id) is ChargeStatus.paid
    assert await stars.provider.refund(key("r"), charge_id) is ChargeStatus.refunded


async def test_status_finds_a_refund_made_outside_envoy(stars) -> None:
    charge_id = await charge(stars)
    await stars.pay(charge_id)
    await stars.adapter.refund_star_payment(42, stars.server.refundable(charge_id))
    assert await stars.provider.get_status(charge_id) is ChargeStatus.refunded


async def test_a_second_payment_of_the_same_invoice_is_returned_at_once(stars) -> None:
    charge_id = await charge(stars)
    first = await stars.pay(charge_id)
    second_id = stars.server.pay_invoice(charge_id)
    duplicate = await stars.provider.record_payment(charge_id, 42, second_id, 50, STARS_NOW)
    assert duplicate is None
    assert stars.server.refunds == [second_id]
    assert await stars.provider.get_status(charge_id) is ChargeStatus.paid
    assert first is not None


async def test_a_payment_for_an_unknown_payload_is_returned(stars) -> None:
    assert await stars.provider.record_payment("f" * 64, 42, "stray", 50, STARS_NOW) is None


async def test_updates_arrive_through_the_adapter(stars) -> None:
    charge_id = await charge(stars)
    query = stars.server.inject_pre_checkout(charge_id)
    paid = stars.server.inject_successful_payment(charge_id)
    refunded = stars.server.inject_refunded_payment(charge_id, paid)
    updates = stars.adapter.updates()
    first = await asyncio.wait_for(anext(updates), 2)
    second = await asyncio.wait_for(anext(updates), 2)
    third = await asyncio.wait_for(anext(updates), 2)
    await updates.aclose()
    assert isinstance(first, PreCheckoutUpdate)
    assert (first.query_id, first.user_id, first.payload) == (query, 42, charge_id)
    assert isinstance(second, PaymentUpdate)
    assert (second.telegram_charge_id, second.refunded, second.amount) == (paid, False, 50)
    assert isinstance(third, PaymentUpdate)
    assert (third.telegram_charge_id, third.refunded) == (refunded, True)


def gift(identity: str, stars_count: int, **extra) -> dict:
    return {"id": identity, "star_count": stars_count, **extra}


def compensator(stars) -> StarsGiftCompensator:
    return StarsGiftCompensator(stars.adapter, stars.store, stars.clock)


def sent_gifts(stars) -> list[dict]:
    return [call.params for call in stars.server.calls if call.method == "sendGift"]


async def test_the_most_valuable_gift_within_the_deposit_is_chosen(stars) -> None:
    stars.server.gifts = [
        gift("15", 15),
        gift("b50", 50),
        gift("a50", 50),
        gift("100", 100),
        gift("premium", 50, is_premium=True),
        gift("0sold", 50, total_count=10, remaining_count=0),
        gift("0mine", 50, total_count=10, remaining_count=5, personal_remaining_count=0),
    ]
    result = await compensator(stars).compensate(key("c"), 77, 60)
    assert (result.status, result.spent) == ("sent", 50)
    [sent] = sent_gifts(stars)
    assert sent["gift_id"] == "a50"
    assert int(sent["user_id"]) == 77
    assert str(sent["pay_for_upgrade"]).lower() == "false"
    assert sent["text"] == GIFT_TEXT
    assert len(GIFT_TEXT) <= 128


async def test_no_affordable_gift_means_no_compensation(stars) -> None:
    stars.server.gifts = [gift("100", 100)]
    result = await compensator(stars).compensate(key("c"), 77, 60)
    assert (result.status, result.spent, result.detail) == ("skipped", 0, "no_suitable_gift")
    assert sent_gifts(stars) == []


async def test_repeating_a_compensation_sends_one_gift(stars) -> None:
    stars.server.gifts = [gift("50", 50)]
    for _ in range(3):
        assert (await compensator(stars).compensate(key("c"), 77, 60)).status == "sent"
    assert len(stars.server.sent_gifts) == 1


async def test_one_gift_transaction_cannot_resolve_two_lost_responses(stars) -> None:
    stars.server.gifts = [gift("50", 50)]
    stars.server.lose_next("sendGift")
    assert (await compensator(stars).compensate(key("c"), 77, 60)).status == "unknown"
    stars.server.fail_next("sendGift", 500)
    assert (await compensator(stars).compensate(key("other"), 77, 60)).status == "unknown"
    for intent in ("c", "other"):
        assert (await compensator(stars).compensate(key(intent), 77, 60)).status == "unknown"
    assert len(stars.server.sent_gifts) == 1


async def test_an_inconclusive_gift_response_does_not_trigger_a_second_send(stars) -> None:
    stars.server.gifts = [gift("50", 50)]
    stars.server.fail_next("sendGift", 500)
    assert (await compensator(stars).compensate(key("c"), 77, 60)).status == "unknown"
    assert stars.server.sent_gifts == []
    assert (await compensator(stars).compensate(key("c"), 77, 60)).status == "unknown"
    assert len(sent_gifts(stars)) == 1


async def test_a_rejected_gift_is_reported_as_failed_and_not_retried(stars) -> None:
    stars.server.gifts = [gift("50", 50)]
    stars.server.fail_next("sendGift", 400)
    for _ in range(2):
        assert (await compensator(stars).compensate(key("c"), 77, 60)).status == "failed"
    assert len(sent_gifts(stars)) == 1


async def test_a_refused_invoice_makes_the_charge_invalid(stars) -> None:
    stars.server.fail_next("sendInvoice", 403)
    for _ in range(2):
        with pytest.raises(InvalidCharge):
            await charge(stars)
    assert await stars.provider.get_status(charge_id_for(key("a"))) is ChargeStatus.absent
    assert [call.method for call in stars.server.calls].count("sendInvoice") == 1


async def test_status_is_unknown_while_transactions_cannot_be_read(stars) -> None:
    charge_id = await charge(stars)
    stars.server.fail_next("getStarTransactions", 500)
    assert await stars.provider.get_status(charge_id) is ChargeStatus.unknown


async def test_status_searches_every_page_of_transactions(stars) -> None:
    charge_id = await charge(stars)
    noise = {"type": "user", "transaction_type": "invoice_payment", "user": {"id": 1}}
    stars.server.transactions.extend(
        {"id": f"other-{index}", "amount": 1, "date": 0, "source": noise} for index in range(150)
    )
    stars.server.pay_invoice(charge_id)
    assert await stars.provider.get_status(charge_id) is ChargeStatus.paid


@pytest.mark.parametrize(
    ("code", "expected"), [(400, ChargeStatus.unknown), (500, ChargeStatus.unknown)]
)
async def test_a_failed_refund_stays_unresolved(stars, code: int, expected: ChargeStatus) -> None:
    charge_id = await charge(stars)
    await stars.pay(charge_id)
    stars.server.fail_next("refundStarPayment", code)
    assert await stars.provider.refund(key("r"), charge_id) is expected
    assert await stars.provider.get_status(charge_id) is ChargeStatus.unknown


async def test_an_already_refunded_payment_counts_as_refunded(stars) -> None:
    charge_id = await charge(stars)
    await stars.pay(charge_id)
    await stars.adapter.refund_star_payment(42, stars.server.refundable(charge_id))
    assert await stars.provider.refund(key("r"), charge_id) is ChargeStatus.refunded
    assert len(stars.server.refunds) == 1


async def test_a_refund_notice_must_match_the_payment(stars) -> None:
    charge_id = await charge(stars)
    await stars.pay(charge_id)
    assert await stars.provider.record_refund(charge_id, "other", 50, STARS_NOW) is None
    assert await stars.provider.record_refund("f" * 64, "other", 50, STARS_NOW) is None
    assert await stars.provider.get_status(charge_id) is ChargeStatus.paid


async def test_a_stray_payment_that_cannot_be_returned_is_raised_for_retry(stars) -> None:
    stars.server.fail_next("refundStarPayment", 500)
    with pytest.raises(StarsUnavailable):
        await stars.provider.record_payment("f" * 64, 42, "stray", 50, STARS_NOW)


@pytest.mark.parametrize("operation", ["payout", "cancel_subscription"])
async def test_stars_has_no_payouts_or_subscriptions_yet(stars, operation: str) -> None:
    assert not stars.provider.capabilities().peer_payout
    assert not stars.provider.capabilities().subscriptions
    call = (
        stars.provider.payout(key("p"), 8, 10)
        if operation == "payout"
        else stars.provider.cancel_subscription(key("s"), "sub")
    )
    with pytest.raises(UnsupportedOperation):
        await call


@pytest.mark.parametrize("code", [400, 500])
async def test_an_unreadable_gift_catalogue_is_retried(stars, code: int) -> None:
    stars.server.gifts = [gift("50", 50)]
    stars.server.fail_next("getAvailableGifts", code)
    assert (await compensator(stars).compensate(key("c"), 77, 60)).status == "unknown"
    assert (await compensator(stars).compensate(key("c"), 77, 60)).status == "sent"


async def test_capture_cannot_win_while_refund_is_in_flight(stars, monkeypatch) -> None:
    charge_id = await charge(stars)
    await stars.pay(charge_id)
    started = asyncio.Event()
    release = asyncio.Event()
    refund = stars.adapter.refund_star_payment

    async def blocked_refund(user_id, telegram_id):
        started.set()
        await release.wait()
        await refund(user_id, telegram_id)

    monkeypatch.setattr(stars.adapter, "refund_star_payment", blocked_refund)
    async with asyncio.TaskGroup() as tasks:
        first = tasks.create_task(stars.provider.refund(key("r"), charge_id))
        try:
            async with asyncio.timeout(5):
                await started.wait()
                with pytest.raises(InvalidCharge, match="refunding"):
                    await stars.provider.capture(key("c"), charge_id)
                assert await stars.provider.refund(key("r"), charge_id) is ChargeStatus.unknown
        finally:
            release.set()
    assert first.result() is ChargeStatus.refunded


async def test_concurrent_invoice_requests_only_send_once(stars) -> None:
    first, second = await asyncio.gather(
        stars.provider.create_charge(key("same"), 42, 50, PURPOSE),
        stars.provider.create_charge(key("same"), 42, 50, PURPOSE),
    )
    assert first.id == second.id
    assert {first.status, second.status} <= {ChargeStatus.pending, ChargeStatus.unknown}
    assert [call.method for call in stars.server.calls].count("sendInvoice") == 1


async def test_stale_reconciliation_cannot_overwrite_capture(stars, monkeypatch) -> None:
    charge_id = await charge(stars)
    await stars.pay(charge_id)
    transactions = stars.adapter.star_transactions

    async def stale_snapshot(offset, limit):
        rows = await transactions(offset, limit)
        assert await stars.provider.capture(key("capture"), charge_id) is ChargeStatus.captured
        return rows

    monkeypatch.setattr(stars.adapter, "star_transactions", stale_snapshot)
    assert await stars.provider.get_status(charge_id) is ChargeStatus.captured


async def test_lost_refund_response_reconciles_using_the_charge_id(stars) -> None:
    charge_id = await charge(stars)
    await stars.pay(charge_id)
    stars.server.lose_next("refundStarPayment")
    assert await stars.provider.refund(key("refund"), charge_id) is ChargeStatus.unknown
    assert await stars.provider.get_status(charge_id) is ChargeStatus.refunded
    assert await stars.provider.refund(key("refund"), charge_id) is ChargeStatus.refunded
    assert [call.method for call in stars.server.calls].count("refundStarPayment") == 1


async def test_a_lost_invoice_response_reconciles_using_the_payment_payload(stars) -> None:
    stars.server.lose_next("sendInvoice")
    charge_id = await charge(stars)
    assert await stars.provider.get_status(charge_id) is ChargeStatus.unknown
    assert (
        await stars.provider.create_charge(key("a"), 42, 50, PURPOSE)
    ).status is ChargeStatus.unknown
    stars.server.pay_invoice(charge_id)
    assert await stars.provider.get_status(charge_id) is ChargeStatus.paid
    assert [call.method for call in stars.server.calls].count("sendInvoice") == 1


@pytest.mark.parametrize("winner", ["refund", "capture"])
async def test_a_stale_refund_claim_respects_the_winning_settlement(
    stars, monkeypatch, winner
) -> None:
    charge_id = await charge(stars)
    await stars.pay(charge_id)
    entered = asyncio.Event()
    release = asyncio.Event()
    replace_charge = stars.store.replace_charge

    async def hold_first_claim(before, after):
        if after.state == "refunding" and not entered.is_set():
            entered.set()
            await release.wait()
        return await replace_charge(before, after)

    monkeypatch.setattr(stars.store, "replace_charge", hold_first_claim)
    first = asyncio.create_task(stars.provider.refund(key("first"), charge_id))
    try:
        async with asyncio.timeout(5):
            await entered.wait()
            status = await getattr(stars.provider, winner)(key("winner"), charge_id)
            assert status is (
                ChargeStatus.refunded if winner == "refund" else ChargeStatus.captured
            )
    finally:
        release.set()
        if winner == "capture":
            with pytest.raises(InvalidCharge, match="captured"):
                await first
        else:
            assert await first is ChargeStatus.refunded
    assert [call.method for call in stars.server.calls].count("refundStarPayment") == (
        winner == "refund"
    )


async def test_stale_invoice_rejection_cannot_overwrite_a_payment_update(
    stars, monkeypatch
) -> None:
    charge_id = charge_id_for(key("a"))

    async def late_rejection(chat_id, title, description, payload, amount):
        first, second = await asyncio.gather(
            *[
                stars.provider.record_payment(payload, chat_id, "payment", amount, STARS_NOW)
                for _ in range(2)
            ]
        )
        assert first == second
        assert first is not None
        raise StarsRejected("late response")

    original = stars.store.replace_charge
    payment_attempts = 0
    both_attempts = asyncio.Event()

    async def concurrent_payment(before, after):
        nonlocal payment_attempts
        if after.state == "paid":
            payment_attempts += 1
            if payment_attempts == 2:
                both_attempts.set()
            else:
                await both_attempts.wait()
        return await original(before, after)

    monkeypatch.setattr(stars.adapter, "send_invoice", late_rejection)
    monkeypatch.setattr(stars.store, "replace_charge", concurrent_payment)
    async with asyncio.timeout(5):
        assert await charge(stars) == charge_id
    assert await stars.provider.get_status(charge_id) is ChargeStatus.paid


async def test_a_refund_update_during_the_local_claim_is_idempotent(stars, monkeypatch) -> None:
    charge_id = await charge(stars)
    await stars.pay(charge_id)
    charge_row = await stars.store.charge(charge_id)
    assert charge_row is not None
    telegram_id = charge_row.telegram_charge_id
    assert telegram_id is not None
    original = stars.store.replace_charge
    notified = None

    async def racing_claim(before, after):
        nonlocal notified
        if before.state == "paid" and after.state == "refunded":
            await original(before, replace(before, state="refunding"))
            notified = True
            return False
        return await original(before, after)

    monkeypatch.setattr(stars.store, "replace_charge", racing_claim)
    event = await stars.provider.record_refund(charge_id, telegram_id, 50, STARS_NOW)
    assert notified
    assert event is not None
    assert await stars.provider.record_refund(charge_id, telegram_id, 50, STARS_NOW) == event
    assert await stars.provider.get_status(charge_id) is ChargeStatus.refunded


async def test_concurrent_compensation_claims_send_one_gift(stars) -> None:
    stars.server.gifts = [gift("gift", 25)]
    handler = compensator(stars)
    one, two = await asyncio.gather(
        handler.compensate(key("same"), 77, 50),
        handler.compensate(key("same"), 77, 50),
    )
    assert {one.status, two.status} <= {"sent", "unknown"}
    assert len(stars.server.sent_gifts) == 1
    with pytest.raises(InvalidCharge, match="another recipient"):
        await handler.compensate(key("same"), 78, 50)
