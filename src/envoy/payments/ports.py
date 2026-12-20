from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal, Protocol

type GoodsKind = Literal["digital_service", "physical_goods"]
type OperationStatus = Literal["done", "unknown"]
type PaymentEventKind = Literal["paid", "refunded", "subscription_canceled", "failed"]
type CompensationStatus = Literal["sent", "skipped", "failed", "unknown"]


GIFT_WARNING = (
    "Если собеседник нарушит договорённость, Envoy может отправить подарок "
    "в качестве компенсации. Сумма залога не возвращается. "
    "Если подходящего подарка нет, компенсации не будет."
)


class PaymentError(Exception):
    pass


class UnsupportedOperation(PaymentError):
    pass


class UnknownCharge(PaymentError):
    pass


class InvalidCharge(PaymentError):
    pass


class ChargeStatus(StrEnum):
    absent = "absent"
    pending = "pending"
    paid = "paid"
    refunded = "refunded"
    captured = "captured"
    unknown = "unknown"


@dataclass(frozen=True)
class ProviderCapabilities:
    holds: bool = False
    refunds: bool = False
    partial_refunds: bool = False
    peer_payout: bool = False
    subscriptions: bool = False
    goods: frozenset[GoodsKind] = frozenset()
    currency: str = "XTR"
    min_amount: int = 1
    max_amount: int = 10_000


@dataclass(frozen=True)
class Purpose:
    title: str
    description: str
    goods: GoodsKind


@dataclass(frozen=True)
class Charge:
    id: str
    payer: int
    amount: int
    status: ChargeStatus


@dataclass(frozen=True)
class PaymentEvent:
    provider_event_id: str
    kind: PaymentEventKind
    charge_id: str
    amount: int
    at: datetime


def charge_id_for(key: bytes) -> str:
    return key.hex()


class PaymentProvider(Protocol):
    def capabilities(self) -> ProviderCapabilities: ...
    async def create_charge(
        self, key: bytes, payer: int, amount: int, purpose: Purpose
    ) -> Charge: ...
    async def get_status(self, charge_id: str) -> ChargeStatus: ...
    async def refund(self, key: bytes, charge_id: str) -> ChargeStatus: ...
    async def capture(self, key: bytes, charge_id: str) -> ChargeStatus: ...
    async def payout(self, key: bytes, recipient: int, amount: int) -> OperationStatus: ...
    async def cancel_subscription(self, key: bytes, subscription_id: str) -> OperationStatus: ...


def check_purchase(capabilities: ProviderCapabilities, amount: int, goods: GoodsKind) -> None:
    if goods not in capabilities.goods:
        raise UnsupportedOperation(f"provider cannot sell {goods}")
    if not capabilities.min_amount <= amount <= capabilities.max_amount:
        raise UnsupportedOperation("amount is outside the provider limits")


@dataclass(frozen=True)
class CompensationResult:
    status: CompensationStatus
    spent: int = 0
    detail: str = ""


class Compensator(Protocol):
    async def compensate(self, key: bytes, recipient: int, amount: int) -> CompensationResult: ...


class NoCompensator:
    async def compensate(self, key: bytes, recipient: int, amount: int) -> CompensationResult:
        return CompensationResult("skipped", detail="compensation_disabled")


class PayoutCompensator:
    def __init__(self, provider: PaymentProvider) -> None:
        self._provider = provider

    async def compensate(self, key: bytes, recipient: int, amount: int) -> CompensationResult:
        if not self._provider.capabilities().peer_payout:
            return CompensationResult("skipped", detail="payout_unsupported")
        if await self._provider.payout(key, recipient, amount) == "unknown":
            return CompensationResult("unknown")
        return CompensationResult("sent", amount)
