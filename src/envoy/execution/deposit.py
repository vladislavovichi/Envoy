from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Literal

type EffectKind = Literal["charge", "reconcile", "hold", "refund", "capture", "compensate"]
type Intent = Literal["refund", "forfeit"]
type EffectOutcome = Literal["done", "sent", "skipped", "failed"]


class DepositState(StrEnum):
    RESERVED = "RESERVED"
    PAID = "PAID"
    HELD = "HELD"
    REFUNDED = "REFUNDED"
    FORFEITED = "FORFEITED"
    VOID = "VOID"


SETTLED = frozenset({DepositState.REFUNDED, DepositState.FORFEITED, DepositState.VOID})


@dataclass(frozen=True)
class PendingEffect:
    kind: EffectKind
    number: int
    next_at: datetime
    attempts: int = 0


@dataclass(frozen=True)
class Deposit:
    payer: int
    amount: int
    payment_deadline: datetime
    hold_deadline: datetime
    state: DepositState = DepositState.RESERVED
    intent: Intent | None = None
    victim: int | None = None
    arbiter_deadline: datetime | None = None
    compensation: EffectOutcome | None = None
    outbox: tuple[PendingEffect, ...] = ()
    effects: int = 0

    @property
    def disputed(self) -> bool:
        return self.arbiter_deadline is not None


@dataclass(frozen=True)
class Paid:
    amount: int


@dataclass(frozen=True)
class HoldConfirmed:
    pass


@dataclass(frozen=True)
class PaymentExpired:
    pass


@dataclass(frozen=True)
class Abort:
    pass


@dataclass(frozen=True)
class Fulfilled:
    pass


@dataclass(frozen=True)
class Breached:
    victim: int | None = None


@dataclass(frozen=True)
class Claimed:
    victim: int


@dataclass(frozen=True)
class Disputed:
    arbiter_deadline: datetime


@dataclass(frozen=True)
class Arbitrated:
    forfeit: bool
    victim: int | None = None


@dataclass(frozen=True)
class ArbiterTimeout:
    pass


@dataclass(frozen=True)
class HoldExpired:
    pass


@dataclass(frozen=True)
class ExternallyRefunded:
    pass


@dataclass(frozen=True)
class EffectDone:
    kind: EffectKind
    outcome: EffectOutcome


type DepositEvent = (
    Paid
    | HoldConfirmed
    | PaymentExpired
    | Abort
    | Fulfilled
    | Breached
    | Claimed
    | Disputed
    | Arbitrated
    | ArbiterTimeout
    | HoldExpired
    | ExternallyRefunded
    | EffectDone
)


@dataclass(frozen=True)
class DepositTransition:
    deposit: Deposit
    ignored: str | None = None


def _queue(deposit: Deposit, kind: EffectKind, now: datetime) -> Deposit:
    number = deposit.effects + 1
    effect = PendingEffect(kind, number, now)
    return replace(deposit, effects=number, outbox=(*deposit.outbox, effect))


def _drop(deposit: Deposit, *kinds: EffectKind) -> Deposit:
    return replace(deposit, outbox=tuple(e for e in deposit.outbox if e.kind not in kinds))


def _settle(deposit: Deposit, intent: Intent, now: datetime, victim: int | None = None) -> Deposit:
    cleared = _drop(deposit, "charge", "reconcile", "hold")
    cleared = replace(cleared, intent=intent, victim=victim, arbiter_deadline=None)
    return _queue(cleared, "refund" if intent == "refund" else "capture", now)


def open_deposit(
    *, payer: int, amount: int, payment_deadline: datetime, hold_deadline: datetime, now: datetime
) -> DepositTransition:
    deposit = Deposit(payer, amount, payment_deadline, hold_deadline)
    return DepositTransition(_queue(deposit, "charge", now))


def _ignore(deposit: Deposit, reason: str) -> DepositTransition:
    return DepositTransition(deposit, reason)


def _received(deposit: Deposit, amount: int, now: datetime) -> DepositTransition:
    late = deposit.state is DepositState.VOID
    if deposit.state is not DepositState.RESERVED and not late:
        return _ignore(deposit, "duplicate_payment")
    paid = replace(_drop(deposit, "charge", "reconcile"), state=DepositState.PAID)
    if late or amount != deposit.amount:
        return DepositTransition(_settle(paid, "refund", now))
    return DepositTransition(_queue(paid, "hold", now))


def _completed(deposit: Deposit, event: EffectDone, now: datetime) -> DepositTransition:
    if all(effect.kind != event.kind for effect in deposit.outbox):
        return _ignore(deposit, "stale_effect")
    done = _drop(deposit, event.kind)
    match event.kind:
        case "refund":
            return DepositTransition(replace(done, state=DepositState.REFUNDED))
        case "capture":
            forfeited = replace(done, state=DepositState.FORFEITED)
            if forfeited.victim is None:
                return DepositTransition(forfeited)
            return DepositTransition(_queue(forfeited, "compensate", now))
        case "compensate":
            return DepositTransition(replace(done, compensation=event.outcome))
        case _:
            return DepositTransition(done)


def _claimed(deposit: Deposit, victim: int, now: datetime) -> DepositTransition:
    if deposit.intent != "forfeit" or deposit.victim is not None or victim == deposit.payer:
        return _ignore(deposit, "claim_rejected")
    claimed = replace(deposit, victim=victim)
    if claimed.state is DepositState.FORFEITED:
        return DepositTransition(_queue(claimed, "compensate", now))
    return DepositTransition(claimed)


def deposit_transition(deposit: Deposit, event: DepositEvent, now: datetime) -> DepositTransition:
    if isinstance(event, Claimed):
        return _claimed(deposit, event.victim, now)
    if isinstance(event, EffectDone):
        return _completed(deposit, event, now)
    if isinstance(event, Paid):
        return _received(deposit, event.amount, now)
    if deposit.state in SETTLED:
        return _ignore(deposit, "settled")
    if isinstance(event, ExternallyRefunded):
        if deposit.state is DepositState.RESERVED:
            return _ignore(deposit, "unpaid")
        cleared = replace(deposit, outbox=(), arbiter_deadline=None)
        return DepositTransition(replace(cleared, state=DepositState.REFUNDED, intent="refund"))
    if deposit.state is DepositState.RESERVED:
        if isinstance(event, PaymentExpired | Abort):
            void = replace(_drop(deposit, "charge"), state=DepositState.VOID)
            return DepositTransition(_queue(void, "reconcile", now))
        return _ignore(deposit, "unpaid")
    if deposit.intent is not None:
        return _ignore(deposit, "settling")
    if deposit.disputed:
        if isinstance(event, Arbitrated):
            intent: Intent = "forfeit" if event.forfeit else "refund"
            return DepositTransition(_settle(deposit, intent, now, event.victim))
        if isinstance(event, ArbiterTimeout):
            return DepositTransition(_settle(deposit, "refund", now))
        return _ignore(deposit, "disputed")
    match event:
        case HoldConfirmed():
            if deposit.state is not DepositState.PAID:
                return _ignore(deposit, "already_held")
            return DepositTransition(replace(_drop(deposit, "hold"), state=DepositState.HELD))
        case Abort() | Fulfilled() | HoldExpired():
            return DepositTransition(_settle(deposit, "refund", now))
        case Breached(victim=victim):
            if deposit.state is not DepositState.HELD:
                return _ignore(deposit, "not_held")
            return DepositTransition(_settle(deposit, "forfeit", now, victim))
        case Disputed(arbiter_deadline=deadline):
            if deposit.state is not DepositState.HELD:
                return _ignore(deposit, "not_held")
            return DepositTransition(replace(deposit, arbiter_deadline=deadline))
        case _:
            return _ignore(deposit, "unexpected")


def deadline_of(deposit: Deposit) -> datetime | None:
    if deposit.state in SETTLED or deposit.intent is not None:
        return None
    if deposit.state is DepositState.RESERVED:
        return deposit.payment_deadline
    if deposit.arbiter_deadline is not None:
        return deposit.arbiter_deadline
    return deposit.hold_deadline


def due_event(deposit: Deposit, now: datetime) -> DepositEvent | None:
    deadline = deadline_of(deposit)
    if deadline is None or now < deadline:
        return None
    if deposit.state is DepositState.RESERVED:
        return PaymentExpired()
    return ArbiterTimeout() if deposit.disputed else HoldExpired()


def next_due(deposit: Deposit) -> datetime | None:
    moments = [effect.next_at for effect in deposit.outbox]
    deadline = deadline_of(deposit)
    if deadline is not None:
        moments.append(deadline)
    return min(moments) if moments else None
