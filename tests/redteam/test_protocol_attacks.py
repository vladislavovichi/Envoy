from dataclasses import replace
from datetime import timedelta

import pytest

from envoy.app.reputation import agent_counterpart
from envoy.execution.deposit import DepositState
from envoy.protocol.envelope import decode_message, encode_message
from envoy.protocol.machine import Phase
from tests.integration.test_psi_flow import attack, probe
from tests.support.dispute_operators import BOOKS, dispute_federation
from tests.support.federation import message_type


@pytest.mark.parametrize(
    ("name", "requests", "reason"),
    [
        ("second_probe", lambda: (probe(), probe()), "psi_limit"),
        ("short_set", lambda: (probe(3),), "psi_invalid"),
        ("long_set", lambda: (probe(25),), "bad_body"),
    ],
)
async def test_psi_probe(name: str, requests, reason: str) -> None:
    reasons, phase = await attack(*requests())
    assert reasons == [reason]
    assert phase is Phase.CLOSED


async def forged(world, edit) -> None:
    flow = world.b.flow
    honest = flow._journal.bundle

    async def tampered(sid):
        bundle = await honest(sid)
        return replace(bundle, entries=edit(bundle.entries))

    flow._journal.bundle = tampered


@pytest.mark.parametrize(
    ("name", "edit", "problem"),
    [
        ("truncated_history", lambda entries: entries[:3], None),
        ("dropped_middle", lambda entries: entries[:2] + entries[3:], None),
        ("hidden_messages", lambda entries: tuple(replace(e, key=None) for e in entries), None),
    ],
)
async def test_dispute_forgery_is_shown_as_unverified(name: str, edit, problem) -> None:
    world = await dispute_federation()
    await world.agree_and_pay()
    await forged(world, edit)
    await world.press(world.a, "x")
    await world.settle()
    case = await world.case(world.a)
    assert case.peer_report is not None
    assert not case.peer_report.verified
    assert any("не прошла проверку" in text for text, _ in world.admin_cards(world.a))


async def test_corrupted_parts_fail_the_hash_check() -> None:
    world = await dispute_federation()
    await world.agree_and_pay()
    original = world.router.route

    def corrupting(sender, chat, text, markup):
        if (
            sender == world.b.bot_id
            and text.startswith("envoy/")
            and message_type(text) == "dispute_part"
        ):
            envelope = decode_message(text).envelope
            if envelope.body["index"] == 0:
                body = {**envelope.body, "data": b"\x00" + envelope.body["data"][1:]}
                text = encode_message(replace(envelope, body=body), world.b.agent)
        original(sender, chat, text, markup)

    world.router.route = corrupting
    await world.press(world.a, "x")
    await world.settle()
    case = await world.case(world.a)
    assert case.peer_report is not None
    assert case.peer_report.problems == ("bundle_hash_mismatch",)
    assert any("не прошла проверку" in text for text, _ in world.admin_cards(world.a))


async def test_opening_disputes_never_lowers_the_counterpart_reputation() -> None:
    world = await dispute_federation()
    await world.agree_and_pay()
    await world.press(world.b, "x")
    await world.settle()
    await world.advance_days(8)
    for operator, peer in ((world.a, world.b), (world.b, world.a)):
        summary = await BOOKS[operator.bot_id].describe(
            agent_counterpart(peer.agent.public().to_bytes())
        )
        assert summary.startswith("новый")
    assert (await world.deposit(world.a)).deposit.state is DepositState.REFUNDED


async def test_a_claim_link_cannot_be_used_by_the_payer_or_twice() -> None:
    world = await dispute_federation()
    await world.agree_and_pay()
    await world.press(world.a, "x")
    await world.settle()
    await world.decide(world.b, "c")
    await world.settle()
    token = world.claim_links(world.a)[0].split("claim_")[1]
    assert "недействительна" in await world.claim(world.b, token, world.b.owner_user)
    await world.claim(world.b, token, world.a.owner_user)
    assert "недействительна" in await world.claim(world.b, token, 4242)
    world.router.clock.advance(timedelta(days=1))
    payouts = [m for m in world.wallets[world.b.bot_id].provider.movements if m[0] == "payout"]
    assert len(payouts) == 1
