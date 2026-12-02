import asyncio
from datetime import timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from envoy.execution.deposit import SETTLED, DepositState, next_due
from envoy.payments.ports import ChargeStatus
from tests.support.deposits import (
    SID,
    VICTIM,
    CrashingWorld,
    SimulatedCrash,
    World,
)

OPERATIONS = ("create_charge", "get_status", "refund", "capture", "payout")

ACTIONS = st.one_of(
    st.just(("pay",)),
    st.just(("redeliver",)),
    st.just(("fulfil",)),
    st.just(("abort",)),
    st.just(("breach",)),
    st.just(("dispute",)),
    st.tuples(st.just("arbitrate"), st.booleans()),
    st.tuples(st.just("wait"), st.sampled_from([1, 60, 1200, 90_000, 700_000])),
    st.tuples(
        st.just("fault"), st.sampled_from(OPERATIONS), st.sampled_from(["unavailable", "lost"])
    ),
    st.tuples(st.just("crash"), st.integers(1, 6)),
)


async def perform(world: CrashingWorld, action: tuple) -> None:
    match action:
        case ("pay",):
            await world.pay()
        case ("redeliver",):
            await world.deliver_payments()
        case ("fulfil",):
            await world.flow.fulfilled(SID, world.payer)
        case ("abort",):
            await world.flow.abort(SID, world.payer)
        case ("breach",):
            await world.flow.breached(SID, world.payer, VICTIM)
        case ("dispute",):
            await world.flow.disputed(SID, world.payer, world.clock.now() + timedelta(days=1))
        case ("arbitrate", forfeit):
            await world.flow.arbitrated(SID, world.payer, forfeit, VICTIM)
        case ("wait", seconds):
            world.clock.advance(timedelta(seconds=seconds))
            await world.flow.run_due(world.clock.now())
        case ("fault", operation, fault):
            world.provider.inject(operation, fault)
        case ("crash", after):
            world.crash_after(after)


def check(world: World, record) -> None:
    charge = record.charge_id
    movements = [name for name, target in world.provider.movements if target == charge]
    assert len(world.provider.charges) <= 1
    assert movements.count("refund") + movements.count("capture") <= 1
    assert [name for name, _ in world.provider.movements].count("payout") <= 1
    deposit = record.deposit
    if deposit.state not in SETTLED:
        assert next_due(deposit) is not None
    if deposit.state is DepositState.REFUNDED:
        assert "capture" not in movements
    if deposit.state is DepositState.FORFEITED:
        assert movements == ["capture"]


async def scenario(actions: list[tuple]) -> None:
    world = CrashingWorld()
    voided = False
    try:
        await world.open()
    except SimulatedCrash:
        world.restart()
    for action in actions:
        try:
            await perform(world, action)
        except SimulatedCrash:
            world.restart()
        record = await world.record()
        if record is not None:
            check(world, record)
            voided = voided or record.deposit.state is DepositState.VOID
            assert not (voided and record.deposit.state is DepositState.HELD)
    world.heal()
    if await world.record() is None:
        await world.open()
    for _ in range(40):
        await world.deliver_payments()
        world.clock.advance(timedelta(days=3))
        await world.flow.run_due(world.clock.now())
    record = await world.record()
    check(world, record)
    assert record.deposit.state in SETTLED
    assert record.deposit.outbox == ()
    status = await world.provider.get_status(record.charge_id)
    assert status in (
        ChargeStatus.absent,
        ChargeStatus.pending,
        ChargeStatus.refunded,
        ChargeStatus.captured,
    )
    if record.charge_id in world.provider.events:
        assert status in (ChargeStatus.refunded, ChargeStatus.captured)


@settings(max_examples=400, deadline=None)
@given(st.lists(ACTIONS, max_size=14))
def test_no_crash_or_fault_loses_or_duplicates_money(actions: list[tuple]) -> None:
    asyncio.run(scenario(actions))
