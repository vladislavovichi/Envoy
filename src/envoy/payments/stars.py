from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal, Protocol

import structlog

from envoy.locale import tr
from envoy.payments.ports import (
    GIFT_WARNING,
    Charge,
    ChargeStatus,
    CompensationResult,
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
from envoy.payments.stars_api import (
    Gift,
    StarsApi,
    StarsRejected,
    StarsUnavailable,
    StarTransaction,
)
from envoy.ports.clock import Clock

logger = structlog.get_logger()

CURRENCY = "XTR"
PAGE = 100
MAX_PAGES = 100
ALREADY_REFUNDED = "CHARGE_ALREADY_REFUNDED"
CLOCK_SKEW = timedelta(minutes=10)
GIFT_TEXT = tr("payment.gift_caption")

type StarsChargeState = Literal["unsent", "pending", "paid", "refunded", "captured"]
type GiftState = Literal["sending", "sent", "failed"]


@dataclass(frozen=True)
class StarsCharge:
    id: str
    payer: int
    amount: int
    state: StarsChargeState
    telegram_charge_id: str | None = None


@dataclass(frozen=True)
class GiftIntent:
    key: str
    recipient: int
    gift_id: str
    star_count: int
    state: GiftState
    at: datetime


@dataclass(frozen=True)
class PreCheckout:
    user_id: int
    currency: str
    amount: int
    payload: str


class StarsStore(Protocol):
    async def charge(self, charge_id: str) -> StarsCharge | None: ...
    async def save_charge(self, charge: StarsCharge) -> None: ...
    async def gift(self, key: str) -> GiftIntent | None: ...
    async def save_gift(self, intent: GiftIntent) -> None: ...


class InMemoryStarsStore:
    def __init__(self) -> None:
        self._charges: dict[str, StarsCharge] = {}
        self._gifts: dict[str, GiftIntent] = {}

    def charges(self) -> list[StarsCharge]:
        return list(self._charges.values())

    async def charge(self, charge_id: str) -> StarsCharge | None:
        return self._charges.get(charge_id)

    async def save_charge(self, charge: StarsCharge) -> None:
        self._charges[charge.id] = charge

    async def gift(self, key: str) -> GiftIntent | None:
        return self._gifts.get(key)

    async def save_gift(self, intent: GiftIntent) -> None:
        self._gifts[intent.key] = intent


async def _transactions(api: StarsApi) -> AsyncIterator[StarTransaction]:
    for page in range(MAX_PAGES):
        batch = await api.star_transactions(page * PAGE, PAGE)
        for transaction in batch:
            yield transaction
        if len(batch) < PAGE:
            return


def _status(charge: StarsCharge) -> ChargeStatus:
    if charge.state == "unsent":
        return ChargeStatus.absent
    return ChargeStatus(charge.state)


def _view(charge: StarsCharge) -> Charge:
    return Charge(charge.id, charge.payer, charge.amount, _status(charge))


def _paid_event(charge_id: str, amount: int, at: datetime) -> PaymentEvent:
    return PaymentEvent(f"paid:{charge_id}", "paid", charge_id, amount, at)


class StarsProvider:
    def __init__(self, api: StarsApi, store: StarsStore, clock: Clock) -> None:
        self._api = api
        self._store = store
        self._clock = clock

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            refunds=True, goods=frozenset({"digital_service"}), currency=CURRENCY
        )

    async def create_charge(self, key: bytes, payer: int, amount: int, purpose: Purpose) -> Charge:
        check_purchase(self.capabilities(), amount, purpose.goods)
        if GIFT_WARNING not in purpose.description:
            raise InvalidCharge("a Stars invoice must carry the gift compensation warning")
        charge_id = charge_id_for(key)
        charge = await self._store.charge(charge_id)
        if charge is not None and (charge.payer, charge.amount) != (payer, amount):
            raise InvalidCharge("the key already describes another charge")
        if charge is not None and charge.state != "unsent":
            return _view(charge)
        charge = StarsCharge(charge_id, payer, amount, "unsent")
        await self._store.save_charge(charge)
        try:
            await self._api.send_invoice(
                payer, purpose.title[:32], purpose.description[:255], charge_id, amount
            )
        except StarsUnavailable:
            return Charge(charge_id, payer, amount, ChargeStatus.unknown)
        except StarsRejected:
            raise InvalidCharge("Telegram refused the invoice") from None
        current = await self._store.charge(charge_id)
        if current is not None and current.state != "unsent":
            return _view(current)
        sent = replace(charge, state="pending")
        await self._store.save_charge(sent)
        return _view(sent)

    async def get_status(self, charge_id: str) -> ChargeStatus:
        charge = await self._store.charge(charge_id)
        if charge is None:
            return ChargeStatus.absent
        if charge.state in ("refunded", "captured"):
            return _status(charge)
        try:
            return _status(await self._reconciled(charge))
        except StarsUnavailable, StarsRejected:
            return ChargeStatus.unknown

    async def _reconciled(self, charge: StarsCharge) -> StarsCharge:
        telegram_id = charge.telegram_charge_id
        refunded: set[str] = set()
        async for item in _transactions(self._api):
            if item.user_id != charge.payer or item.kind != "invoice_payment":
                continue
            if item.direction == "outgoing":
                refunded.add(item.id)
            elif telegram_id is None and item.payload == charge.id:
                telegram_id = item.id
        if telegram_id is None:
            return charge
        state: StarsChargeState = "refunded" if telegram_id in refunded else "paid"
        updated = replace(charge, state=state, telegram_charge_id=telegram_id)
        if updated != charge:
            await self._store.save_charge(updated)
        return updated

    async def _known(self, charge_id: str) -> StarsCharge:
        charge = await self._store.charge(charge_id)
        if charge is None:
            raise UnknownCharge(charge_id)
        return charge

    async def refund(self, key: bytes, charge_id: str) -> ChargeStatus:
        charge = await self._known(charge_id)
        if charge.state == "refunded":
            return ChargeStatus.refunded
        if charge.state != "paid" or charge.telegram_charge_id is None:
            raise InvalidCharge(f"cannot refund a {charge.state} charge")
        try:
            await self._api.refund_star_payment(charge.payer, charge.telegram_charge_id)
        except StarsUnavailable:
            return ChargeStatus.unknown
        except StarsRejected as error:
            if ALREADY_REFUNDED not in error.description:
                return ChargeStatus.unknown
        await self._store.save_charge(replace(charge, state="refunded"))
        return ChargeStatus.refunded

    async def capture(self, key: bytes, charge_id: str) -> ChargeStatus:
        charge = await self._known(charge_id)
        if charge.state == "captured":
            return ChargeStatus.captured
        if charge.state != "paid":
            raise InvalidCharge(f"cannot capture a {charge.state} charge")
        await self._store.save_charge(replace(charge, state="captured"))
        return ChargeStatus.captured

    async def payout(self, key: bytes, recipient: int, amount: int) -> OperationStatus:
        raise UnsupportedOperation("Stars cannot be paid to another user")

    async def cancel_subscription(self, key: bytes, subscription_id: str) -> OperationStatus:
        raise UnsupportedOperation("Stars subscriptions are not supported yet")

    async def matches(self, query: PreCheckout) -> bool:
        charge = await self._store.charge(query.payload)
        return (
            charge is not None
            and charge.state in ("unsent", "pending")
            and (charge.payer, charge.amount) == (query.user_id, query.amount)
            and query.currency == CURRENCY
        )

    async def record_payment(
        self, payload: str, payer: int, telegram_charge_id: str, amount: int, at: datetime
    ) -> PaymentEvent | None:
        charge = await self._store.charge(payload)
        if charge is None or charge.payer != payer:
            logger.warning("stars_payment_without_charge")
            await self._return_stray(payer, telegram_charge_id)
            return None
        if charge.telegram_charge_id not in (None, telegram_charge_id):
            logger.warning("stars_duplicate_payment")
            await self._return_stray(payer, telegram_charge_id)
            return None
        if charge.state in ("unsent", "pending"):
            await self._store.save_charge(
                replace(charge, state="paid", telegram_charge_id=telegram_charge_id)
            )
        elif charge.telegram_charge_id is None:
            return None
        return _paid_event(charge.id, amount, at)

    async def record_refund(
        self, payload: str, telegram_charge_id: str, amount: int, at: datetime
    ) -> PaymentEvent | None:
        charge = await self._store.charge(payload)
        if charge is None or charge.telegram_charge_id != telegram_charge_id:
            return None
        await self._store.save_charge(replace(charge, state="refunded"))
        return PaymentEvent(f"refunded:{charge.id}", "refunded", charge.id, amount, at)

    async def _return_stray(self, payer: int, telegram_charge_id: str) -> None:
        try:
            await self._api.refund_star_payment(payer, telegram_charge_id)
        except StarsRejected as error:
            if ALREADY_REFUNDED not in error.description:
                logger.error("stars_stray_refund_rejected")
        except StarsUnavailable:
            logger.error("stars_stray_refund_unavailable")
            raise


def choose_gift(gifts: list[Gift], amount: int) -> Gift | None:
    suitable = [
        gift
        for gift in gifts
        if gift.star_count <= amount
        and not gift.is_premium
        and gift.remaining_count != 0
        and gift.personal_remaining_count != 0
    ]
    return min(suitable, key=lambda gift: (-gift.star_count, gift.id), default=None)


class StarsGiftCompensator:
    def __init__(self, api: StarsApi, store: StarsStore, clock: Clock) -> None:
        self._api = api
        self._store = store
        self._clock = clock

    async def compensate(self, key: bytes, recipient: int, amount: int) -> CompensationResult:
        intent = await self._store.gift(key.hex())
        try:
            if intent is None:
                chosen = choose_gift(await self._api.available_gifts(), amount)
                if chosen is None:
                    return CompensationResult("skipped", detail="no_suitable_gift")
                intent = GiftIntent(
                    key.hex(),
                    recipient,
                    chosen.id,
                    chosen.star_count,
                    "sending",
                    self._clock.now(),
                )
                await self._store.save_gift(intent)
            elif intent.state == "sending" and await self._delivered(intent):
                return await self._finish(intent, "sent")
            if intent.state == "sent":
                return CompensationResult("sent", intent.star_count)
            if intent.state == "failed":
                return CompensationResult("failed", detail="gift_rejected")
            await self._api.send_gift(intent.recipient, intent.gift_id, GIFT_TEXT)
        except StarsUnavailable:
            return CompensationResult("unknown")
        except StarsRejected:
            if intent is None:
                return CompensationResult("unknown")
            logger.error("stars_gift_rejected")
            return await self._finish(intent, "failed")
        return await self._finish(intent, "sent")

    async def _delivered(self, intent: GiftIntent) -> bool:
        earliest = intent.at - CLOCK_SKEW
        async for item in _transactions(self._api):
            if (
                item.direction == "outgoing"
                and item.kind == "gift_purchase"
                and item.user_id == intent.recipient
                and item.gift_id == intent.gift_id
                and item.at >= earliest
            ):
                return True
        return False

    async def _finish(self, intent: GiftIntent, state: GiftState) -> CompensationResult:
        await self._store.save_gift(replace(intent, state=state))
        if state == "sent":
            return CompensationResult("sent", intent.star_count)
        return CompensationResult("failed", detail="gift_rejected")
