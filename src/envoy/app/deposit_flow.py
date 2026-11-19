import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256

import structlog

from envoy.app.deposit_ports import DepositRecord, DepositRepository, StaleDeposit
from envoy.domain.canonical import encode
from envoy.domain.ids import SessionId
from envoy.execution.deposit import (
    Abort,
    Arbitrated,
    Breached,
    Claimed,
    DepositEvent,
    DepositState,
    Disputed,
    EffectDone,
    EffectKind,
    ExternallyRefunded,
    Fulfilled,
    HoldConfirmed,
    Paid,
    PendingEffect,
    deposit_transition,
    due_event,
    open_deposit,
)
from envoy.payments.ports import (
    ChargeStatus,
    Compensator,
    PaymentError,
    PaymentEvent,
    PaymentProvider,
    Purpose,
    charge_id_for,
)
from envoy.ports.clock import Clock

logger = structlog.get_logger()

RETRY = timedelta(seconds=30)
MAX_BACKOFF = 120
MAX_STEPS = 16
SETTLEMENTS: dict[EffectKind, ChargeStatus] = {
    "refund": ChargeStatus.refunded,
    "capture": ChargeStatus.captured,
}

type DepositListener = Callable[[DepositRecord], Awaitable[None]]


def effect_key(sid: SessionId, payer: int, kind: EffectKind, number: int) -> bytes:
    return sha256(encode([sid, payer, kind, number])).digest()


class DepositFlow:
    def __init__(
        self,
        repo: DepositRepository,
        provider: PaymentProvider,
        compensator: Compensator,
        clock: Clock,
        retry: timedelta = RETRY,
    ) -> None:
        self._repo = repo
        self._provider = provider
        self._compensator = compensator
        self._clock = clock
        self._retry = retry
        self._listeners: dict[int, DepositListener] = {}
        self._locks: dict[tuple[SessionId, int], asyncio.Lock] = {}

    @property
    def provider(self) -> PaymentProvider:
        return self._provider

    def subscribe(self, bot_id: int, listener: DepositListener) -> None:
        self._listeners[bot_id] = listener

    def _lock(self, sid: SessionId, payer: int) -> asyncio.Lock:
        return self._locks.setdefault((sid, payer), asyncio.Lock())

    async def get(self, sid: SessionId, payer: int) -> DepositRecord | None:
        return await self._repo.get(sid, payer)

    async def for_session(self, sid: SessionId) -> list[DepositRecord]:
        return await self._repo.for_session(sid)

    async def payable(self, charge_id: str) -> bool:
        record = await self._repo.by_charge(charge_id)
        if record is None or record.deposit.state is not DepositState.RESERVED:
            return False
        return self._clock.now() < record.deposit.payment_deadline

    async def open(
        self,
        sid: SessionId,
        payer: int,
        amount: int,
        purpose: Purpose,
        *,
        payment_deadline: datetime,
        hold_deadline: datetime,
    ) -> DepositRecord:
        async with self._lock(sid, payer):
            record = await self._repo.get(sid, payer)
            if record is None:
                opened = open_deposit(
                    payer=payer,
                    amount=amount,
                    payment_deadline=payment_deadline,
                    hold_deadline=hold_deadline,
                    now=self._clock.now(),
                ).deposit
                key = effect_key(sid, payer, "charge", opened.outbox[0].number)
                record = await self._repo.save(
                    DepositRecord(sid, charge_id_for(key), purpose, opened)
                )
            return await self._drive(record)

    async def _apply(
        self, record: DepositRecord, event: DepositEvent, event_id: str | None = None
    ) -> DepositRecord:
        result = deposit_transition(record.deposit, event, self._clock.now())
        if result.ignored is not None:
            logger.info("deposit_event_ignored", sid=str(record.sid), reason=result.ignored)
            if event_id is None:
                return record
        return await self._repo.save(replace(record, deposit=result.deposit), event_id=event_id)

    async def handle(
        self, sid: SessionId, payer: int, event: DepositEvent, event_id: str | None = None
    ) -> DepositRecord | None:
        async with self._lock(sid, payer):
            record = await self._repo.get(sid, payer)
            if record is None:
                return None
            record = await self._apply(record, event, event_id)
            return await self._drive(record)

    async def abort(self, sid: SessionId, payer: int) -> DepositRecord | None:
        return await self.handle(sid, payer, Abort())

    async def fulfilled(self, sid: SessionId, payer: int) -> DepositRecord | None:
        return await self.handle(sid, payer, Fulfilled())

    async def breached(self, sid: SessionId, payer: int, victim: int) -> DepositRecord | None:
        return await self.handle(sid, payer, Breached(victim))

    async def claim(self, sid: SessionId, payer: int, victim: int) -> DepositRecord | None:
        return await self.handle(sid, payer, Claimed(victim))

    async def disputed(
        self, sid: SessionId, payer: int, arbiter_deadline: datetime
    ) -> DepositRecord | None:
        return await self.handle(sid, payer, Disputed(arbiter_deadline))

    async def arbitrated(
        self, sid: SessionId, payer: int, forfeit: bool, victim: int | None = None
    ) -> DepositRecord | None:
        return await self.handle(sid, payer, Arbitrated(forfeit, victim))

    async def on_payment_event(self, event: PaymentEvent) -> bool:
        if event.kind not in ("paid", "refunded"):
            return False
        found = await self._repo.by_charge(event.charge_id)
        if found is None:
            logger.warning("payment_event_without_deposit", payment_event=event.provider_event_id)
            return False
        if await self._repo.event_seen(event.provider_event_id):
            await self.handle_due(found.sid, found.deposit.payer)
            return True
        translated: DepositEvent = (
            Paid(event.amount) if event.kind == "paid" else ExternallyRefunded()
        )
        await self.handle(found.sid, found.deposit.payer, translated, event.provider_event_id)
        return True

    async def handle_due(self, sid: SessionId, payer: int) -> None:
        async with self._lock(sid, payer):
            record = await self._repo.get(sid, payer)
            if record is None:
                return
            expired = due_event(record.deposit, self._clock.now())
            if expired is not None:
                record = await self._apply(record, expired)
            await self._drive(record)

    async def run_due(self, now: datetime) -> None:
        for record in await self._repo.due(now):
            try:
                await self.handle_due(record.sid, record.deposit.payer)
            except StaleDeposit:
                logger.warning("deposit_conflict", sid=str(record.sid))

    async def publish(self) -> None:
        for record in await self._repo.unreported():
            try:
                for listener in list(self._listeners.values()):
                    await listener(record)
            except Exception:
                logger.exception("deposit_listener_failed", sid=str(record.sid))
                continue
            async with self._lock(record.sid, record.deposit.payer):
                current = await self._repo.get(record.sid, record.deposit.payer)
                if current is not None and current.deposit.state is record.deposit.state:
                    await self._repo.save(replace(current, reported=record.deposit.state))

    async def _drive(self, record: DepositRecord) -> DepositRecord:
        for _ in range(MAX_STEPS):
            now = self._clock.now()
            effect = next((item for item in record.deposit.outbox if item.next_at <= now), None)
            if effect is None:
                return record
            try:
                event = await self._execute(record, effect)
            except PaymentError as error:
                logger.warning(
                    "payment_effect_refused", sid=str(record.sid), error=type(error).__name__
                )
                event = Abort() if effect.kind == "charge" else None
            except OSError, TimeoutError:
                event = None
            if event is None:
                record = await self._postpone(record, effect)
            else:
                record = await self._apply(record, event)
        return record

    async def _postpone(self, record: DepositRecord, effect: PendingEffect) -> DepositRecord:
        attempts = effect.attempts + 1
        delay = self._retry * min(2 ** (attempts - 1), MAX_BACKOFF)
        later = replace(effect, attempts=attempts, next_at=self._clock.now() + delay)
        outbox = tuple(
            later if item.number == effect.number else item for item in record.deposit.outbox
        )
        return await self._repo.save(
            replace(record, deposit=replace(record.deposit, outbox=outbox))
        )

    async def _execute(self, record: DepositRecord, effect: PendingEffect) -> DepositEvent | None:
        deposit = record.deposit
        key = effect_key(record.sid, deposit.payer, effect.kind, effect.number)
        match effect.kind:
            case "charge":
                charge = await self._provider.create_charge(
                    key, deposit.payer, deposit.amount, record.purpose
                )
                status = charge.status
                if status is ChargeStatus.unknown:
                    status = await self._provider.get_status(record.charge_id)
                if status is ChargeStatus.paid:
                    return Paid(deposit.amount)
                return EffectDone("charge", "done") if status is ChargeStatus.pending else None
            case "reconcile":
                status = await self._provider.get_status(record.charge_id)
                if status is ChargeStatus.paid:
                    return Paid(deposit.amount)
                if status is ChargeStatus.unknown:
                    return None
                return EffectDone("reconcile", "done")
            case "hold":
                return HoldConfirmed()
            case "refund" | "capture":
                return await self._settle(record, key, effect.kind)
            case "compensate":
                assert deposit.victim is not None
                result = await self._compensator.compensate(key, deposit.victim, deposit.amount)
                if result.status == "unknown":
                    return None
                if result.status != "sent":
                    logger.warning(
                        "deposit_compensation_not_sent",
                        sid=str(record.sid),
                        status=result.status,
                        detail=result.detail,
                    )
                return EffectDone("compensate", result.status)

    async def _settle(
        self, record: DepositRecord, key: bytes, kind: EffectKind
    ) -> DepositEvent | None:
        final = SETTLEMENTS[kind]
        current = await self._provider.get_status(record.charge_id)
        if current is final:
            return EffectDone(kind, "done")
        if current is ChargeStatus.refunded:
            return ExternallyRefunded()
        if current is not ChargeStatus.paid:
            return None
        settle = self._provider.refund if kind == "refund" else self._provider.capture
        status = await settle(key, record.charge_id)
        if status is ChargeStatus.unknown:
            status = await self._provider.get_status(record.charge_id)
        return EffectDone(kind, "done") if status is final else None
