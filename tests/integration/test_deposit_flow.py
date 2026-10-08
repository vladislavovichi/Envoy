from datetime import timedelta

import pytest

from envoy.domain.events import ChecklistOpened, DepositChanged
from envoy.execution.deposit import DepositState
from envoy.mandate.schema import Mandate
from envoy.protocol.machine import Phase
from tests.support.deposit_operators import DepositFederation, deposit_federation
from tests.support.federation import mirrored_mandate, primary_mandate


def with_deposit(
    base: Mandate, *, amount: int = 50, limit: int = 100, fallback: str | None = None, **extra
) -> Mandate:
    data = base.model_dump(mode="python")
    data["limits"] = {**data["limits"], "max_deposit": limit}
    data["deposit"] = {
        "required": "always",
        "amount": amount,
        "provider": "fake",
        "fallback": fallback,
        **extra,
    }
    return Mandate.model_validate(data)


async def started(a_mandate=None, b_mandate=None, **options) -> DepositFederation:
    world = await deposit_federation(
        a_mandate or with_deposit(primary_mandate()),
        b_mandate or with_deposit(mirrored_mandate()),
        **options,
    )
    await world.open()
    return world


async def agreed_and_paid() -> DepositFederation:
    world = await started()
    await world.approve_all()
    await world.pay(world.a)
    await world.pay(world.b)
    await world.settle()
    return world


async def states(world: DepositFederation) -> list[DepositState | None]:
    result = []
    for operator in (world.a, world.b):
        record = await world.deposit(operator)
        result.append(None if record is None else record.deposit.state)
    return result


async def test_a_deal_with_a_deposit_waits_for_the_owner_before_any_invoice() -> None:
    world = await started()
    assert await states(world) == [None, None]
    assert world.invoices() == []
    assert True in [await world.pending(operator) for operator in (world.a, world.b)]


async def test_nothing_commits_until_both_deposits_are_held() -> None:
    world = await started()
    await world.approve_all()
    assert await states(world) == [DepositState.RESERVED, DepositState.RESERVED]
    await world.pay(world.a)
    await world.settle()
    assert await world.phases() != [Phase.EXECUTING, Phase.EXECUTING]
    await world.pay(world.b)
    await world.settle()
    assert await world.phases() == [Phase.EXECUTING, Phase.EXECUTING]
    assert await states(world) == [DepositState.HELD, DepositState.HELD]


async def test_each_side_releases_only_the_other_sides_deposit() -> None:
    world = await agreed_and_paid()
    await world.confirm_counterpart(world.a)
    await world.settle()
    assert await states(world) == [DepositState.HELD, DepositState.REFUNDED]
    await world.confirm_counterpart(world.b)
    await world.settle()
    assert await states(world) == [DepositState.REFUNDED, DepositState.REFUNDED]
    assert sorted(name for name, _ in world.movements()) == ["refund", "refund"]


async def test_the_journal_records_every_deposit_state() -> None:
    world = await agreed_and_paid()
    for operator in (world.a, world.b):
        events = await operator.journal.events(world.sid)
        seen = [event.state for event in events if isinstance(event, DepositChanged)]
        assert seen[-1] == "HELD"
        assert len([event for event in events if isinstance(event, ChecklistOpened)]) == 1


async def test_an_unpaid_window_aborts_and_refunds_the_payer_who_paid() -> None:
    world = await started()
    await world.approve_all()
    await world.pay(world.a)
    await world.settle()
    await world.advance(timedelta(minutes=18))
    await world.settle()
    assert Phase.EXECUTING not in await world.phases()
    assert await states(world) == [DepositState.REFUNDED, DepositState.VOID]
    assert [name for name, _ in world.movements()] == ["refund"]


async def test_the_owner_declining_the_deposit_deal_moves_no_money() -> None:
    world = await started()
    await world.decide_all(approve=False)
    await world.settle()
    assert await states(world) == [None, None]
    assert world.invoices() == []


async def test_a_deposit_over_the_mandate_limit_is_denied_before_any_invoice() -> None:
    world = await started(
        with_deposit(primary_mandate(), amount=50, limit=10),
        with_deposit(mirrored_mandate(), amount=50, limit=10),
    )
    await world.approve_all()
    assert Phase.EXECUTING not in await world.phases()
    assert world.invoices() == []


@pytest.mark.parametrize(
    "peer",
    [mirrored_mandate(), with_deposit(mirrored_mandate(), amount=60)],
)
async def test_a_required_deposit_without_a_common_term_rejects(peer: Mandate) -> None:
    world = await started(with_deposit(primary_mandate()), peer)
    assert await world.phases() == [Phase.CLOSED, Phase.CLOSED]
    assert "deposit_unavailable" in world.reject_reasons()
    assert world.invoices() == []


async def test_a_mandate_allows_going_on_without_a_deposit() -> None:
    world = await started(with_deposit(primary_mandate(), fallback="disabled"), mirrored_mandate())
    await world.approve_all()
    assert await world.phases() == [Phase.EXECUTING, Phase.EXECUTING]
    assert world.invoices() == []


async def test_a_provider_that_cannot_sell_these_goods_is_never_offered() -> None:
    world = await started(goods=frozenset({"physical_goods"}))
    assert await world.phases() == [Phase.CLOSED, Phase.CLOSED]
    assert world.invoices() == []


async def test_a_restart_while_waiting_for_payment_keeps_one_charge_per_side() -> None:
    world = await started()
    await world.approve_all()
    world.restart_b()
    await world.pay(world.a)
    await world.pay(world.b)
    await world.settle()
    assert await world.phases() == [Phase.EXECUTING, Phase.EXECUTING]
    assert len(world.invoices()) == 2
