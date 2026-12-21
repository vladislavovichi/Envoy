from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

import pytest

from envoy.payments.disabled import DisabledProvider
from envoy.payments.fake import FakeProvider
from envoy.payments.ports import (
    GIFT_WARNING,
    ChargeStatus,
    InvalidCharge,
    NoCompensator,
    PaymentProvider,
    PayoutCompensator,
    Purpose,
    UnknownCharge,
    UnsupportedOperation,
    charge_id_for,
)
from envoy.payments.registry import compensators, payment_providers
from envoy.payments.stars import StarsProvider
from envoy.ports.registry import UnknownImplementation
from tests.support.stars import stars_harness

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
PURPOSE = Purpose("Залог за бронирование", GIFT_WARNING, "digital_service")


def key(name: str) -> bytes:
    return sha256(name.encode()).digest()


@dataclass
class Harness:
    provider: Any

    async def pay(self, charge_id: str):
        return await self.provider.pay(charge_id, NOW)

    def unavailable(self, operation: str) -> None:
        self.provider.inject(operation, "unavailable")

    def lose_response(self, operation: str) -> None:
        self.provider.inject(operation, "lost")

    @property
    def money_movements(self) -> list[tuple[str, str]]:
        return self.provider.movements

    def remote(self, operation: str) -> bool:
        return True


@pytest.fixture(params=["fake", "stars"])
async def harness(request, fake_bot_api):
    if request.param == "fake":
        yield Harness(FakeProvider())
        return
    async with stars_harness(fake_bot_api) as built:
        yield built


async def charged(harness: Harness, name: str = "charge", amount: int = 50) -> str:
    charge = await harness.provider.create_charge(key(name), 7, amount, PURPOSE)
    assert charge.id == charge_id_for(key(name))
    return charge.id


async def paid(harness: Harness, name: str = "charge") -> str:
    charge_id = await charged(harness, name)
    await harness.pay(charge_id)
    return charge_id


async def test_repeating_a_charge_with_the_same_key_creates_one_charge(harness) -> None:
    first = await harness.provider.create_charge(key("a"), 7, 50, PURPOSE)
    second = await harness.provider.create_charge(key("a"), 7, 50, PURPOSE)
    assert first == second
    assert await harness.provider.get_status(first.id) is ChargeStatus.pending


async def test_the_same_key_cannot_describe_another_charge(harness) -> None:
    await charged(harness)
    with pytest.raises(InvalidCharge):
        await harness.provider.create_charge(key("charge"), 7, 51, PURPOSE)


async def test_a_second_delivery_of_the_payment_event_is_identical(harness) -> None:
    charge_id = await charged(harness)
    first = await harness.pay(charge_id)
    assert await harness.pay(charge_id) == first
    assert await harness.provider.get_status(charge_id) is ChargeStatus.paid


@pytest.mark.parametrize(
    ("operation", "final"),
    [("refund", ChargeStatus.refunded), ("capture", ChargeStatus.captured)],
)
async def test_repeating_a_settlement_moves_money_once(harness, operation, final) -> None:
    charge_id = await paid(harness)
    settle = getattr(harness.provider, operation)
    assert await settle(key(operation), charge_id) is final
    assert await settle(key(operation), charge_id) is final
    assert await settle(key("another"), charge_id) is final
    assert harness.money_movements.count((operation, charge_id)) == 1


@pytest.mark.parametrize(("first", "second"), [("refund", "capture"), ("capture", "refund")])
async def test_refund_and_capture_exclude_each_other(harness, first, second) -> None:
    charge_id = await paid(harness)
    await getattr(harness.provider, first)(key(first), charge_id)
    with pytest.raises(InvalidCharge):
        await getattr(harness.provider, second)(key(second), charge_id)


@pytest.mark.parametrize("operation", ["refund", "capture"])
async def test_an_unpaid_charge_cannot_be_settled(harness, operation) -> None:
    charge_id = await charged(harness)
    with pytest.raises(InvalidCharge):
        await getattr(harness.provider, operation)(key(operation), charge_id)


async def test_unknown_charges_are_reported(harness) -> None:
    assert await harness.provider.get_status("missing") is ChargeStatus.absent
    with pytest.raises(UnknownCharge):
        await harness.provider.refund(key("r"), "missing")


async def test_an_unavailable_provider_reports_unknown_and_status_resolves_it(harness) -> None:
    harness.unavailable("create_charge")
    charge = await harness.provider.create_charge(key("a"), 7, 50, PURPOSE)
    assert charge.status is ChargeStatus.unknown
    if isinstance(harness.provider, StarsProvider):
        assert await harness.provider.get_status(charge.id) is ChargeStatus.unknown
        retried = await harness.provider.create_charge(key("a"), 7, 50, PURPOSE)
        assert retried.status is ChargeStatus.unknown
    else:
        assert await harness.provider.get_status(charge.id) is ChargeStatus.absent
        retried = await harness.provider.create_charge(key("a"), 7, 50, PURPOSE)
        assert retried.status is ChargeStatus.pending


@pytest.mark.parametrize(
    ("operation", "final"),
    [("refund", ChargeStatus.refunded), ("capture", ChargeStatus.captured)],
)
async def test_a_lost_response_is_resolved_by_status_without_a_second_movement(
    harness, operation, final
) -> None:
    if not harness.remote(operation):
        pytest.skip(f"{operation} makes no remote call for this provider")
    charge_id = await paid(harness)
    harness.lose_response(operation)
    settle = getattr(harness.provider, operation)
    assert await settle(key(operation), charge_id) is ChargeStatus.unknown
    assert await harness.provider.get_status(charge_id) is final
    assert await settle(key(operation), charge_id) is final
    assert harness.money_movements.count((operation, charge_id)) == 1


@pytest.mark.parametrize("amount", [0, -1, 10_001])
async def test_amounts_outside_the_limits_are_refused(harness, amount) -> None:
    with pytest.raises(UnsupportedOperation):
        await harness.provider.create_charge(key("a"), 7, amount, PURPOSE)


async def test_goods_the_provider_cannot_sell_are_refused(harness) -> None:
    provider = FakeProvider(goods=frozenset({"digital_service"}))
    physical = Purpose("Залог", "описание", "physical_goods")
    with pytest.raises(UnsupportedOperation):
        await provider.create_charge(key("a"), 7, 50, physical)


async def test_operations_outside_the_capabilities_are_refused() -> None:
    provider = FakeProvider(peer_payout=False, subscriptions=False)
    with pytest.raises(UnsupportedOperation):
        await provider.payout(key("p"), 8, 10)
    with pytest.raises(UnsupportedOperation):
        await provider.cancel_subscription(key("s"), "sub")


async def test_payouts_and_cancellations_are_idempotent() -> None:
    provider = FakeProvider()
    for _ in range(2):
        assert await provider.payout(key("p"), 8, 10) == "done"
        assert await provider.cancel_subscription(key("s"), "sub") == "done"
    assert provider.movements == [("payout", "8"), ("cancel_subscription", "sub")]


@pytest.mark.parametrize(
    "call",
    [
        lambda provider: provider.create_charge(key("a"), 7, 50, PURPOSE),
        lambda provider: provider.refund(key("a"), "x"),
        lambda provider: provider.capture(key("a"), "x"),
        lambda provider: provider.payout(key("a"), 7, 1),
        lambda provider: provider.cancel_subscription(key("a"), "x"),
    ],
)
async def test_the_disabled_provider_refuses_every_money_operation(call) -> None:
    provider: PaymentProvider = DisabledProvider()
    assert not provider.capabilities().goods
    assert await provider.get_status("x") is ChargeStatus.absent
    with pytest.raises(UnsupportedOperation):
        await call(provider)


async def test_the_payout_compensator_pays_the_injured_party_once() -> None:
    provider = FakeProvider()
    compensator = PayoutCompensator(provider)
    first = await compensator.compensate(key("c"), 8, 30)
    assert (first.status, first.spent) == ("sent", 30)
    await compensator.compensate(key("c"), 8, 30)
    assert provider.movements == [("payout", "8")]


async def test_the_payout_compensator_skips_a_provider_without_payouts() -> None:
    result = await PayoutCompensator(FakeProvider(peer_payout=False)).compensate(key("c"), 8, 30)
    assert (result.status, result.spent) == ("skipped", 0)


async def test_no_compensator_promises_nothing() -> None:
    result = await NoCompensator().compensate(key("c"), 8, 30)
    assert (result.status, result.spent) == ("skipped", 0)


def test_implementations_are_selected_by_name() -> None:
    assert isinstance(payment_providers.create("disabled"), DisabledProvider)
    assert isinstance(payment_providers.create("fake"), FakeProvider)
    assert isinstance(compensators.create("none", provider=DisabledProvider()), NoCompensator)
    with pytest.raises(UnknownImplementation):
        payment_providers.create("fiat")
