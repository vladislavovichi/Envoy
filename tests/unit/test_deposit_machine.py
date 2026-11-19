from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from envoy.execution.deposit import (
    Abort,
    ArbiterTimeout,
    Arbitrated,
    Breached,
    Claimed,
    Deposit,
    DepositState,
    Disputed,
    EffectDone,
    ExternallyRefunded,
    Fulfilled,
    HoldConfirmed,
    HoldExpired,
    Paid,
    PaymentExpired,
    deposit_transition,
    due_event,
    open_deposit,
)

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
WINDOW = NOW + timedelta(minutes=15)
HOLD = NOW + timedelta(days=7)


def opened(**changes: object) -> Deposit:
    deposit = open_deposit(
        payer=7, amount=50, payment_deadline=WINDOW, hold_deadline=HOLD, now=NOW
    ).deposit
    return replace(deposit, **changes)


def run(deposit: Deposit, *events: object) -> Deposit:
    for event in events:
        deposit = deposit_transition(deposit, event, NOW).deposit
    return deposit


def pending(deposit: Deposit) -> list[str]:
    return [effect.kind for effect in deposit.outbox]


def held() -> Deposit:
    return run(opened(), EffectDone("charge", "done"), Paid(50), HoldConfirmed())


def test_opening_reserves_and_asks_for_a_charge() -> None:
    deposit = opened()
    assert deposit.state is DepositState.RESERVED
    assert pending(deposit) == ["charge"]


def test_payment_leads_through_paid_to_held() -> None:
    paid = run(opened(), EffectDone("charge", "done"), Paid(50))
    assert paid.state is DepositState.PAID
    assert pending(paid) == ["hold"]
    assert held().state is DepositState.HELD
    assert pending(held()) == []


def test_a_wrong_amount_is_returned_not_held() -> None:
    deposit = run(opened(), Paid(49))
    assert deposit.intent == "refund"
    assert "refund" in pending(deposit)


@pytest.mark.parametrize("event", [Abort(), PaymentExpired()])
def test_an_unpaid_deposit_becomes_void_and_is_reconciled(event: object) -> None:
    deposit = run(opened(), event)
    assert deposit.state is DepositState.VOID
    assert pending(deposit) == ["reconcile"]


@pytest.mark.parametrize("state", [DepositState.VOID])
def test_a_late_payment_is_always_refunded(state: DepositState) -> None:
    deposit = run(opened(), PaymentExpired(), Paid(50))
    assert deposit.state is DepositState.PAID
    assert deposit.intent == "refund"
    assert "refund" in pending(deposit)
    assert run(deposit, EffectDone("refund", "done")).state is DepositState.REFUNDED


@pytest.mark.parametrize("event", [Fulfilled(), Abort(), HoldExpired()])
def test_every_good_ending_refunds(event: object) -> None:
    deposit = run(held(), event)
    assert deposit.intent == "refund"
    assert pending(deposit) == ["refund"]
    assert run(deposit, EffectDone("refund", "done")).state is DepositState.REFUNDED


def test_a_breach_forfeits_and_then_compensates() -> None:
    deposit = run(held(), Breached(victim=8), EffectDone("capture", "done"))
    assert deposit.state is DepositState.FORFEITED
    assert pending(deposit) == ["compensate"]
    finished = run(deposit, EffectDone("compensate", "skipped"))
    assert finished.state is DepositState.FORFEITED
    assert finished.compensation == "skipped"
    assert pending(finished) == []


@pytest.mark.parametrize("later", [Fulfilled(), Abort(), HoldExpired(), Breached(victim=9)])
def test_the_first_settlement_intent_wins(later: object) -> None:
    refunding = run(held(), Fulfilled())
    assert run(refunding, later) == refunding
    forfeiting = run(held(), Breached(victim=8))
    assert run(forfeiting, later) == forfeiting


@pytest.mark.parametrize("ignored", [Fulfilled(), Abort(), HoldExpired(), Breached(victim=8)])
def test_a_disputed_deposit_waits_for_the_arbiter(ignored: object) -> None:
    disputed = run(held(), Disputed(HOLD))
    assert run(disputed, ignored) == disputed


@pytest.mark.parametrize(
    ("event", "intent"),
    [
        (Arbitrated(forfeit=True, victim=8), "forfeit"),
        (Arbitrated(forfeit=False), "refund"),
        (ArbiterTimeout(), "refund"),
    ],
)
def test_the_arbiter_or_its_timeout_settles_a_dispute(event: object, intent: str) -> None:
    assert run(held(), Disputed(HOLD), event).intent == intent


def test_arbitration_without_a_dispute_changes_nothing() -> None:
    assert run(held(), Arbitrated(forfeit=True, victim=8)) == held()
    assert run(held(), ArbiterTimeout()) == held()


@pytest.mark.parametrize(
    "event",
    [Paid(50), Fulfilled(), Abort(), Breached(victim=8), HoldConfirmed(), PaymentExpired()],
)
def test_a_settled_deposit_never_moves_again(event: object) -> None:
    refunded = run(held(), Fulfilled(), EffectDone("refund", "done"))
    assert run(refunded, event) == refunded


def test_an_external_refund_settles_the_deposit() -> None:
    deposit = run(held(), ExternallyRefunded())
    assert deposit.state is DepositState.REFUNDED
    assert pending(deposit) == []


def test_a_stale_effect_result_is_ignored() -> None:
    assert run(held(), EffectDone("refund", "done")) == held()


def test_effect_numbers_are_unique_and_stable() -> None:
    deposit = run(held(), Breached(victim=8))
    number = deposit.outbox[0].number
    assert run(deposit, Fulfilled()).outbox[0].number == number
    compensating = run(deposit, EffectDone("capture", "done"))
    assert compensating.outbox[0].number > number


def test_a_deadline_produces_its_event_only_when_due() -> None:
    assert due_event(opened(), NOW) is None
    assert due_event(opened(), WINDOW) == PaymentExpired()
    assert due_event(held(), WINDOW) is None
    assert due_event(held(), HOLD) == HoldExpired()
    disputed = run(held(), Disputed(HOLD + timedelta(days=1)))
    assert due_event(disputed, HOLD) is None
    assert due_event(disputed, HOLD + timedelta(days=1)) == ArbiterTimeout()
    assert due_event(run(held(), Fulfilled()), HOLD) is None


def test_a_claim_after_the_forfeit_sends_one_compensation() -> None:
    forfeited = run(held(), Disputed(HOLD), Arbitrated(forfeit=True), EffectDone("capture", "done"))
    assert forfeited.state is DepositState.FORFEITED
    assert pending(forfeited) == []
    claimed = run(forfeited, Claimed(8))
    assert pending(claimed) == ["compensate"]
    assert run(claimed, Claimed(9)) == claimed


def test_a_claim_made_while_the_capture_is_pending_waits_for_it() -> None:
    capturing = run(held(), Disputed(HOLD), Arbitrated(forfeit=True), Claimed(8))
    assert pending(capturing) == ["capture"]
    assert pending(run(capturing, EffectDone("capture", "done"))) == ["compensate"]


@pytest.mark.parametrize("deposit_events", [(), (Fulfilled(),)])
def test_a_claim_on_a_deposit_that_is_not_forfeited_is_ignored(deposit_events: tuple) -> None:
    deposit = run(held(), *deposit_events)
    assert run(deposit, Claimed(8)) == deposit


def test_the_payer_cannot_claim_their_own_deposit() -> None:
    forfeited = run(held(), Disputed(HOLD), Arbitrated(forfeit=True), EffectDone("capture", "done"))
    assert run(forfeited, Claimed(7)) == forfeited
