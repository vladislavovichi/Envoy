from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import datetime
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
GIFT_TEXT = tr("payment.gift_caption")

type StarsChargeState = Literal[
    "unsent",
    "invoicing",
    "invoice_rejected",
    "pending",
    "paid",
    "refunding",
    "refunded",
    "captured",
]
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
    async def insert_charge(self, charge: StarsCharge) -> bool: ...
    async def replace_charge(self, before: StarsCharge, after: StarsCharge) -> bool: ...
    async def gift(self, key: str) -> GiftIntent | None: ...
    async def insert_gift(self, intent: GiftIntent) -> bool: ...
    async def finish_gift(self, key: str, state: Literal["sent", "failed"]) -> None: ...


def valid_transition(before: StarsCharge, after: StarsCharge) -> bool:
    transitions: dict[StarsChargeState, tuple[StarsChargeState, ...]] = {
        "unsent": ("paid", "refunded"),
        "invoicing": ("pending", "invoice_rejected", "paid", "refunded"),
        "pending": ("paid", "refunded"),
        "paid": ("captured", "refunding", "refunded"),
        "refunding": ("refunded",),
    }
    return (
        (before.id, before.payer, before.amount) == (after.id, after.payer, after.amount)
        and before.telegram_charge_id in (None, after.telegram_charge_id)
        and after.state in transitions.get(before.state, ())
        and (after.telegram_charge_id is not None or after.state in ("pending", "invoice_rejected"))
    )


class InMemoryStarsStore:
    def __init__(self) -> None:
        self._charges: dict[str, StarsCharge] = {}
        self._gifts: dict[str, GiftIntent] = {}

    def charges(self) -> list[StarsCharge]:
        return list(self._charges.values())

    async def charge(self, charge_id: str) -> StarsCharge | None:
        return self._charges.get(charge_id)

    async def insert_charge(self, charge: StarsCharge) -> bool:
        if charge.id in self._charges:
            return False
        self._charges[charge.id] = charge
        return True

    async def replace_charge(self, before: StarsCharge, after: StarsCharge) -> bool:
        if self._charges.get(before.id) != before or not valid_transition(before, after):
            return False
        if after.telegram_charge_id is not None and any(
            item.id != after.id and item.telegram_charge_id == after.telegram_charge_id
            for item in self._charges.values()
        ):
            return False
        self._charges[before.id] = after
        return True

    async def gift(self, key: str) -> GiftIntent | None:
        return self._gifts.get(key)

    async def insert_gift(self, intent: GiftIntent) -> bool:
        if intent.key in self._gifts:
            return False
        self._gifts[intent.key] = intent
        return True

    async def finish_gift(self, key: str, state: Literal["sent", "failed"]) -> None:
        intent = self._gifts.get(key)
        if intent is not None and intent.state == "sending":
            self._gifts[key] = replace(intent, state=state)


async def _transactions(api: StarsApi) -> AsyncIterator[StarTransaction]:
    for page in range(MAX_PAGES):
        batch = await api.star_transactions(page * PAGE, PAGE)
        for transaction in batch:
            yield transaction
        if len(batch) < PAGE:
            return


def _status(charge: StarsCharge) -> ChargeStatus:
    if charge.state == "invoice_rejected":
        return ChargeStatus.absent
    if charge.state in ("unsent", "invoicing", "refunding"):
        return ChargeStatus.unknown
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
        charge = StarsCharge(charge_id, payer, amount, "invoicing")
        if not await self._store.insert_charge(charge):
            current = await self._known(charge_id)
            if (current.payer, current.amount) != (payer, amount):
                raise InvalidCharge("the key already describes another charge")
            if current.state == "invoice_rejected":
                raise InvalidCharge("Telegram refused the invoice")
            return _view(current)
        try:
            await self._api.send_invoice(
                payer, purpose.title[:32], purpose.description[:255], charge_id, amount
            )
        except StarsUnavailable:
            return _view(await self._known(charge_id))
        except StarsRejected:
            if await self._store.replace_charge(charge, replace(charge, state="invoice_rejected")):
                raise InvalidCharge("Telegram refused the invoice") from None
        else:
            await self._store.replace_charge(charge, replace(charge, state="pending"))
        return _view(await self._known(charge_id))

    async def get_status(self, charge_id: str) -> ChargeStatus:
        charge = await self._store.charge(charge_id)
        if charge is None:
            return ChargeStatus.absent
        if charge.state in ("refunded", "captured", "invoice_rejected"):
            return _status(charge)
        try:
            return _status(await self._reconciled(charge))
        except StarsUnavailable, StarsRejected:
            return ChargeStatus.unknown

    async def _reconciled(self, charge: StarsCharge) -> StarsCharge:
        telegram_id = charge.telegram_charge_id
        refunded: set[str] = set()
        async for item in _transactions(self._api):
            if (item.user_id, item.amount, item.kind) != (
                charge.payer,
                charge.amount,
                "invoice_payment",
            ):
                continue
            if item.direction == "outgoing":
                refunded.add(item.id)
            elif telegram_id is None and item.payload == charge.id:
                telegram_id = item.id
        if telegram_id is None or (charge.state == "refunding" and telegram_id not in refunded):
            return await self._known(charge.id)
        state: StarsChargeState = "refunded" if telegram_id in refunded else "paid"
        updated = replace(charge, state=state, telegram_charge_id=telegram_id)
        if updated != charge and await self._store.replace_charge(charge, updated):
            return updated
        return await self._known(charge.id)

    async def _known(self, charge_id: str) -> StarsCharge:
        charge = await self._store.charge(charge_id)
        if charge is None:
            raise UnknownCharge(charge_id)
        return charge

    async def refund(self, key: bytes, charge_id: str) -> ChargeStatus:
        charge = await self._known(charge_id)
        if charge.state == "refunded":
            return ChargeStatus.refunded
        if charge.state == "refunding":
            return await self.get_status(charge_id)
        if charge.state != "paid" or charge.telegram_charge_id is None:
            raise InvalidCharge(f"cannot refund a {charge.state} charge")
        claimed = replace(charge, state="refunding")
        if not await self._store.replace_charge(charge, claimed):
            current = await self._known(charge_id)
            if current.state in ("refunding", "refunded"):
                return _status(current)
            raise InvalidCharge(f"cannot refund a {current.state} charge")
        try:
            await self._api.refund_star_payment(charge.payer, charge.telegram_charge_id)
        except StarsUnavailable:
            return _status(await self._known(charge_id))
        except StarsRejected as error:
            if ALREADY_REFUNDED not in error.description:
                return _status(await self._known(charge_id))
        await self._store.replace_charge(claimed, replace(claimed, state="refunded"))
        return _status(await self._known(charge_id))

    async def capture(self, key: bytes, charge_id: str) -> ChargeStatus:
        charge = await self._known(charge_id)
        if charge.state == "paid":
            await self._store.replace_charge(charge, replace(charge, state="captured"))
            charge = await self._known(charge_id)
        if charge.state == "captured":
            return ChargeStatus.captured
        raise InvalidCharge(f"cannot capture a {charge.state} charge")

    async def payout(self, key: bytes, recipient: int, amount: int) -> OperationStatus:
        raise UnsupportedOperation("Stars cannot be paid to another user")

    async def cancel_subscription(self, key: bytes, subscription_id: str) -> OperationStatus:
        raise UnsupportedOperation("Stars subscriptions are not supported yet")

    async def matches(self, query: PreCheckout) -> bool:
        charge = await self._store.charge(query.payload)
        return (
            charge is not None
            and charge.state in ("unsent", "invoicing", "pending")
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
        if charge.state in ("unsent", "invoicing", "pending") and charge.telegram_charge_id is None:
            paid = replace(charge, state="paid", telegram_charge_id=telegram_charge_id)
            if await self._store.replace_charge(charge, paid):
                return _paid_event(charge.id, amount, at)
            charge = await self._known(charge.id)
        if charge.telegram_charge_id == telegram_charge_id:
            return _paid_event(charge.id, amount, at)
        logger.warning("stars_duplicate_payment")
        await self._return_stray(payer, telegram_charge_id)
        return None

    async def record_refund(
        self, payload: str, telegram_charge_id: str, amount: int, at: datetime
    ) -> PaymentEvent | None:
        charge = await self._store.charge(payload)
        if charge is None or (charge.telegram_charge_id, charge.amount) != (
            telegram_charge_id,
            amount,
        ):
            return None
        if charge.state in ("paid", "refunding"):
            await self._store.replace_charge(charge, replace(charge, state="refunded"))
            charge = await self._known(payload)
        if charge.state == "refunding":
            await self._store.replace_charge(charge, replace(charge, state="refunded"))
            charge = await self._known(payload)
        if charge.state != "refunded":
            return None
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
        if intent is not None:
            return self._result(intent, recipient)
        try:
            chosen = choose_gift(await self._api.available_gifts(), amount)
        except StarsUnavailable, StarsRejected:
            return CompensationResult("unknown")
        if chosen is None:
            return CompensationResult("skipped", detail="no_suitable_gift")
        intent = GiftIntent(
            key.hex(), recipient, chosen.id, chosen.star_count, "sending", self._clock.now()
        )
        if not await self._store.insert_gift(intent):
            current = await self._store.gift(intent.key)
            assert current is not None
            return self._result(current, recipient)
        try:
            await self._api.send_gift(intent.recipient, intent.gift_id, GIFT_TEXT)
        except StarsUnavailable:
            # The outgoing transaction does not carry our intent key. A purchase for
            # this recipient and gift could belong to any of several attempts.
            return CompensationResult("unknown")
        except StarsRejected:
            logger.error("stars_gift_rejected")
            await self._store.finish_gift(intent.key, "failed")
            return CompensationResult("failed", detail="gift_rejected")
        await self._store.finish_gift(intent.key, "sent")
        return CompensationResult("sent", intent.star_count)

    @staticmethod
    def _result(intent: GiftIntent, recipient: int) -> CompensationResult:
        if intent.recipient != recipient:
            raise InvalidCharge("the key already describes another recipient")
        if intent.state == "sent":
            return CompensationResult("sent", intent.star_count)
        if intent.state == "failed":
            return CompensationResult("failed", detail="gift_rejected")
        return CompensationResult("unknown")
