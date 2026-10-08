from dataclasses import replace
from datetime import datetime
from typing import Literal

from envoy.payments.ports import (
    Charge,
    ChargeStatus,
    GoodsKind,
    InvalidCharge,
    OperationStatus,
    PaymentEvent,
    ProviderCapabilities,
    Purpose,
    UnknownCharge,
    UnsupportedOperation,
    charge_id_for,
    check_purchase,
)

type Fault = Literal["unavailable", "lost"]

ALL_GOODS: frozenset[GoodsKind] = frozenset({"digital_service", "physical_goods"})


class FakeProvider:
    def __init__(
        self,
        *,
        peer_payout: bool = True,
        subscriptions: bool = True,
        goods: frozenset[GoodsKind] = ALL_GOODS,
    ) -> None:
        self._capabilities = ProviderCapabilities(
            refunds=True,
            peer_payout=peer_payout,
            subscriptions=subscriptions,
            goods=goods,
        )
        self.charges: dict[str, Charge] = {}
        self.events: dict[str, PaymentEvent] = {}
        self.movements: list[tuple[str, str]] = []
        self._done: set[tuple[str, str]] = set()
        self._faults: dict[str, list[Fault]] = {}

    def capabilities(self) -> ProviderCapabilities:
        return self._capabilities

    def inject(self, operation: str, fault: Fault) -> None:
        self._faults.setdefault(operation, []).append(fault)

    def _fault(self, operation: str) -> Fault | None:
        queued = self._faults.get(operation)
        return queued.pop(0) if queued else None

    async def create_charge(self, key: bytes, payer: int, amount: int, purpose: Purpose) -> Charge:
        check_purchase(self._capabilities, amount, purpose.goods)
        charge_id = charge_id_for(key)
        existing = self.charges.get(charge_id)
        if existing is not None and (existing.payer, existing.amount) != (payer, amount):
            raise InvalidCharge("the key already describes another charge")
        fault = self._fault("create_charge")
        if fault == "unavailable":
            return Charge(charge_id, payer, amount, ChargeStatus.unknown)
        charge = existing or Charge(charge_id, payer, amount, ChargeStatus.pending)
        self.charges[charge_id] = charge
        if fault == "lost":
            return replace(charge, status=ChargeStatus.unknown)
        return charge

    async def pay(self, charge_id: str, at: datetime) -> PaymentEvent:
        event = self.events.get(charge_id)
        if event is not None:
            return event
        charge = self._known(charge_id)
        self.charges[charge_id] = replace(charge, status=ChargeStatus.paid)
        event = PaymentEvent(f"paid:{charge_id}", "paid", charge_id, charge.amount, at)
        self.events[charge_id] = event
        return event

    def _known(self, charge_id: str) -> Charge:
        charge = self.charges.get(charge_id)
        if charge is None:
            raise UnknownCharge(charge_id)
        return charge

    async def get_status(self, charge_id: str) -> ChargeStatus:
        if self._fault("get_status") is not None:
            return ChargeStatus.unknown
        charge = self.charges.get(charge_id)
        return ChargeStatus.absent if charge is None else charge.status

    async def refund(self, key: bytes, charge_id: str) -> ChargeStatus:
        return self._settle("refund", charge_id, ChargeStatus.refunded)

    async def capture(self, key: bytes, charge_id: str) -> ChargeStatus:
        return self._settle("capture", charge_id, ChargeStatus.captured)

    def _settle(self, operation: str, charge_id: str, final: ChargeStatus) -> ChargeStatus:
        charge = self._known(charge_id)
        fault = self._fault(operation)
        if fault == "unavailable":
            return ChargeStatus.unknown
        if charge.status is not final:
            if charge.status is not ChargeStatus.paid:
                raise InvalidCharge(f"cannot {operation} a {charge.status} charge")
            self.charges[charge_id] = replace(charge, status=final)
            self.movements.append((operation, charge_id))
        return ChargeStatus.unknown if fault == "lost" else final

    async def payout(self, key: bytes, recipient: int, amount: int) -> OperationStatus:
        if not self._capabilities.peer_payout:
            raise UnsupportedOperation("payouts are not supported")
        return self._once("payout", key, str(recipient))

    async def cancel_subscription(self, key: bytes, subscription_id: str) -> OperationStatus:
        if not self._capabilities.subscriptions:
            raise UnsupportedOperation("subscriptions are not supported")
        return self._once("cancel_subscription", key, subscription_id)

    def _once(self, operation: str, key: bytes, target: str) -> OperationStatus:
        fault = self._fault(operation)
        if fault == "unavailable":
            return "unknown"
        marker = (operation, key.hex())
        if marker not in self._done:
            self._done.add(marker)
            self.movements.append((operation, target))
        return "unknown" if fault == "lost" else "done"
