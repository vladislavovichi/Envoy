import json

from structlog.testing import capture_logs

from envoy.domain.events import ArbiterDecided, DisputeOpened
from envoy.execution.deposit import DepositState
from envoy.journal.verifier import JournalVerifier
from envoy.protocol.envelope import decode_message
from envoy.protocol.machine import Phase
from tests.integration.test_psi_flow import calendar, freelance, options
from tests.support.dispute_operators import dispute_federation
from tests.support.federation import mirrored_mandate, primary_mandate, two_operators
from tests.support.mandates import SLOTS


def everything_public(router, logs) -> str:
    protocol = [str(decode_message(text).envelope.body) for _, _, text in router.log]
    return "\n".join(protocol) + json.dumps(logs, default=str)


async def journal_dump(operator, sid) -> str:
    return " ".join(event.model_dump_json() for event in await operator.journal.events(sid))


async def test_private_values_stay_out_of_messages_journals_and_logs() -> None:
    hidden_a, hidden_b = (1, 5), (2, 6)
    with capture_logs() as logs:
        router, a, b = await two_operators(
            calendar(primary_mandate(), [1, 3, 5]),
            calendar(mirrored_mandate(), [2, 3, 6]),
            **options(),
        )
        sid = await a.flow.open(b.bot_id, a.owner_id)
        await router.settle()
    assert (await a.repo.get(sid)).phase is Phase.EXECUTING
    public = everything_public(router, logs)
    assert repr(SLOTS[3]) in public
    for index in (*hidden_a, *hidden_b):
        assert repr(SLOTS[index]) not in public
        assert SLOTS[index].isoformat() not in public
    for operator, hidden in ((a, hidden_b), (b, hidden_a)):
        dump = await journal_dump(operator, sid)
        assert SLOTS[3].strftime("%Y-%m-%dT%H:%M") in dump
        assert all(SLOTS[index].strftime("%Y-%m-%dT%H:%M") not in dump for index in hidden)


async def test_reservation_prices_stay_out_of_messages_journals_and_logs() -> None:
    with capture_logs() as logs:
        router, a, b = await two_operators(
            freelance(True, 4000), freelance(False, 2500), **options()
        )
        sid = await a.flow.open(b.bot_id, a.owner_id)
        await router.settle()
    assert (await a.repo.get(sid)).phase is Phase.CLOSED
    public = everything_public(router, logs)
    for reservation in ("4000", "2500"):
        assert reservation not in public
    for operator in (a, b):
        dump = await journal_dump(operator, sid)
        assert "4000" not in dump
        assert "2500" not in dump


async def test_a_dispute_is_settled_from_both_journals_after_both_operators_restart() -> None:
    world = await dispute_federation()
    await world.agree_and_pay()
    await world.press(world.a, "x")
    await world.router.pump()
    world.restart_a()
    world.restart_b()
    await world.settle()
    for operator in (world.a, world.b):
        case = await world.case(operator)
        assert case.peer_report is not None
        assert case.peer_report.verified, case.peer_report.problems
        entries = await operator.journal_store.read(world.sid)
        JournalVerifier().verify(entries, {entries[0].author: operator.agent.public()})
    assert await world.decide(world.b, "c") == "Решение принято"
    assert await world.decide(world.a, "o") == "Решение принято"
    await world.settle()
    assert (await world.deposit(world.b)).deposit.state is DepositState.FORFEITED
    assert (await world.deposit(world.a)).deposit.state is DepositState.REFUNDED
    assert await world.phases() == [Phase.RESOLVED, Phase.RESOLVED]
    for operator in (world.a, world.b):
        events = await operator.journal.events(world.sid)
        assert len([e for e in events if isinstance(e, DisputeOpened)]) == 1
        assert len([e for e in events if isinstance(e, ArbiterDecided)]) == 1
