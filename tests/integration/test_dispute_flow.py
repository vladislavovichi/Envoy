import re
from datetime import timedelta

import pytest

from envoy.domain.events import ArbiterDecided, DisputeOpened
from envoy.execution.deposit import DepositState
from envoy.protocol.envelope import decode_message
from envoy.protocol.machine import Phase
from tests.support.dispute_operators import ADMINS, DisputeFederation, dispute_federation
from tests.support.federation import message_type


async def executed() -> DisputeFederation:
    world = await dispute_federation()
    await world.agree_and_pay()
    return world


async def disputed() -> DisputeFederation:
    world = await executed()
    await world.press(world.a, "x")
    await world.settle()
    return world


async def deposit_state(world, operator) -> DepositState:
    return (await world.deposit(operator)).deposit.state


async def test_one_side_opening_a_dispute_freezes_both_deposits() -> None:
    world = await disputed()
    assert await world.phases() == [Phase.DISPUTED, Phase.DISPUTED]
    for operator in (world.a, world.b):
        assert (await world.deposit(operator)).deposit.disputed
        events = await operator.journal.events(world.sid)
        assert len([event for event in events if isinstance(event, DisputeOpened)]) == 1


async def test_each_arbiter_sees_a_verified_bundle_of_the_other_side() -> None:
    world = await disputed()
    for operator in (world.a, world.b):
        case = await world.case(operator)
        assert case.peer_report is not None
        assert case.peer_report.verified, case.peer_report.problems
        assert case.own_report.chain_ok
        cards = world.admin_cards(operator)
        assert any("проверена" in text for text, _ in cards)
        assert any(markup is not None for _, markup in cards)


async def test_the_bundle_sent_to_the_peer_hides_the_deposit_payer() -> None:
    world = await disputed()
    case = await world.case(world.b)
    assert case.peer_report.withheld > 0
    from envoy.journal.bundle import decode_bundle, join_parts

    bundle = decode_bundle(join_parts([case.parts[index] for index in range(case.total)]))
    assert all(
        entry.payload_ciphertext is None
        for entry in bundle.entries
        if entry.type.value != "peer_message"
    )


async def test_dispute_parts_are_not_copied_into_the_journal() -> None:
    world = await disputed()
    for operator in (world.a, world.b):
        events = await operator.journal.events(world.sid)
        texts = [event.text for event in events if hasattr(event, "text")]
        assert "dispute_part" not in {message_type(text) for text in texts}


@pytest.mark.parametrize("lost", ["dispute", "dispute_part"])
async def test_a_lost_part_of_the_dispute_is_retransmitted(lost: str) -> None:
    world = await executed()
    world.router.drop_next(lambda sender, chat, text: message_type(text) == lost)
    await world.press(world.a, "x")
    await world.settle()
    for operator in (world.a, world.b):
        case = await world.case(operator)
        assert case.peer_report is not None
        assert case.peer_report.verified


async def test_a_verdict_for_the_counterpart_forfeits_and_offers_a_claim_link() -> None:
    world = await disputed()
    assert await world.decide(world.b, "c") == "Решение принято"
    await world.settle()
    assert await deposit_state(world, world.b) is DepositState.FORFEITED
    assert await deposit_state(world, world.a) is DepositState.HELD
    assert (await world.phases())[1] is Phase.RESOLVED
    links = world.claim_links(world.a)
    assert len(links) == 1
    assert re.fullmatch(r"https://t\.me/envoy_502_bot\?start=claim_[A-Za-z0-9_-]{32}", links[0])
    events = await world.b.journal.events(world.sid)
    verdicts = [event for event in events if isinstance(event, ArbiterDecided)]
    assert [(v.outcome, v.attestation) for v in verdicts] == [("favor_counterpart", "arbiter")]


async def test_nothing_is_compensated_until_the_link_is_opened_once() -> None:
    world = await disputed()
    await world.decide(world.b, "c")
    await world.settle()
    wallet = world.wallets[world.b.bot_id]
    assert [name for name, _ in wallet.provider.movements] == ["capture"]
    token = world.claim_links(world.a)[0].split("claim_")[1]
    reply = await world.claim(world.b, token, world.a.owner_user)
    assert "отправлен" in reply
    assert (await world.claim(world.b, token, world.a.owner_user)) == reply
    stranger = await world.claim(world.b, token, 31337)
    assert "недействительна" in stranger
    assert [name for name, _ in wallet.provider.movements] == ["capture", "payout"]


@pytest.mark.parametrize("who", ["payer", "garbage", "late"])
async def test_unusable_claims_move_nothing(who: str) -> None:
    world = await disputed()
    await world.decide(world.b, "c")
    await world.settle()
    token = world.claim_links(world.a)[0].split("claim_")[1]
    user = world.a.owner_user
    if who == "payer":
        user = world.b.owner_user
    if who == "garbage":
        token = "A" * 32
    if who == "late":
        world.router.clock.advance(timedelta(days=31))
    assert "недействительна" in await world.claim(world.b, token, user)
    assert [name for name, _ in world.wallets[world.b.bot_id].provider.movements] == ["capture"]


@pytest.mark.parametrize("choice", ["o", "b"])
async def test_other_verdicts_refund_the_local_deposit(choice: str) -> None:
    world = await disputed()
    await world.decide(world.b, choice)
    await world.settle()
    assert await deposit_state(world, world.b) is DepositState.REFUNDED
    assert world.claim_links(world.a) == []


async def test_a_second_press_does_not_change_the_verdict() -> None:
    world = await disputed()
    await world.decide(world.b, "o")
    await world.settle()
    assert await world.decide(world.b, "c") == "Решение уже принято"
    assert await deposit_state(world, world.b) is DepositState.REFUNDED
    events = await world.b.journal.events(world.sid)
    assert len([event for event in events if isinstance(event, ArbiterDecided)]) == 1


async def test_only_the_arbiter_can_decide() -> None:
    world = await disputed()
    assert await world.decide(world.b, "c", admin=31337) == "Недостаточно прав"
    assert await deposit_state(world, world.b) is DepositState.HELD
    assert ADMINS[world.b.bot_id] != 31337


async def test_arbiter_silence_returns_both_deposits() -> None:
    world = await disputed()
    await world.advance_days(8)
    assert await deposit_state(world, world.a) is DepositState.REFUNDED
    assert await deposit_state(world, world.b) is DepositState.REFUNDED
    assert await world.decide(world.b, "c") == "Срок решения истёк"
    assert await world.press(world.a, "x") == "Срок решения истёк"


async def test_a_restart_during_the_transfer_still_delivers_the_bundle() -> None:
    world = await executed()
    for _ in range(3):
        world.router.drop_next(lambda sender, chat, text: message_type(text) == "dispute_part")
    await world.press(world.a, "x")
    await world.router.pump()
    world.restart_b()
    await world.settle()
    case = await world.case(world.b)
    assert case.peer_report is not None
    assert case.peer_report.verified


async def test_a_dispute_needs_a_committed_deal() -> None:
    world = await dispute_federation()
    await world.open()
    assert await world.press(world.a, "x") == "Решение уже не требуется"
    assert await world.case(world.a) is None


async def test_a_claim_message_from_the_peer_is_shown_once() -> None:
    world = await disputed()
    await world.decide(world.b, "c")
    await world.settle()
    claims = [text for _, _, text in world.router.log if message_type(text) == "claim"]
    assert len({decode_message(text).envelope.seq for text in claims}) == 1
    assert len(world.claim_links(world.a)) == 1


def notices(world, operator) -> list[str]:
    return [text for text, _ in world.router.owner_messages.get(operator.owner_user, [])]


async def test_a_new_counterpart_is_announced_as_new() -> None:
    world = await executed()
    for operator in (world.a, world.b):
        assert any(
            "Репутация агента собеседника · новый собеседник · сделок пока нет" in t
            for t in notices(world, operator)
        )


async def test_an_upheld_complaint_counts_as_a_breach_for_the_next_deal() -> None:
    world = await disputed()
    await world.decide(world.b, "o")
    await world.settle()
    from envoy.app.reputation import agent_counterpart
    from tests.support.dispute_operators import BOOKS

    peer = agent_counterpart(world.a.agent.public().to_bytes())
    assert (await BOOKS[world.b.bot_id].describe(peer)).startswith("выполнено 0 · сорвано 1")
    own = agent_counterpart(world.b.agent.public().to_bytes())
    assert (await BOOKS[world.a.bot_id].describe(own)).startswith("новый собеседник")


async def test_confirming_the_counterpart_counts_as_fulfilled() -> None:
    world = await executed()
    await world.confirm_counterpart(world.a)
    await world.settle()
    from envoy.app.reputation import agent_counterpart
    from tests.support.dispute_operators import BOOKS

    peer = agent_counterpart(world.b.agent.public().to_bytes())
    assert (await BOOKS[world.a.bot_id].describe(peer)).startswith("выполнено 1 · сорвано 0")


async def test_the_arbiter_card_shows_the_counterpart_reputation() -> None:
    world = await disputed()
    assert any("Репутация собеседника" in text for text, _ in world.admin_cards(world.b))


async def test_reputation_never_reaches_the_protocol() -> None:
    world = await disputed()
    for _, _, text in world.router.log:
        body = str(decode_message(text).envelope.body)
        assert "репутац" not in body.lower()
        assert "оценка" not in body


async def test_disputed_rejects_f_and_x_as_already_open() -> None:
    world = await disputed()
    cards = list(world.admin_cards(world.a))

    assert await world.press(world.a, "f") == "Спор уже открыт"
    assert await world.press(world.a, "x") == "Спор уже открыт"
    assert world.admin_cards(world.a) == cards


async def test_decided_rejects_f_and_x_as_already_decided() -> None:
    world = await disputed()
    await world.decide(world.a, "o")

    assert await world.press(world.a, "f") == "Решение уже принято"
    assert await world.press(world.a, "x") == "Решение уже принято"


async def test_each_owner_receives_the_local_review_deadline() -> None:
    world = await disputed()
    for operator in (world.a, world.b):
        case = await world.case(operator)
        notices = [
            text
            for text, _ in world.router.owner_messages[operator.owner_user]
            if "Срок решения" in text
        ]
        assert len(notices) == 1
        assert case.terms in notices[0]
        assert f"{case.deadline:%d.%m.%Y %H:%M} UTC" in notices[0]


async def test_invalid_buttons_cannot_open_or_resolve_a_dispute() -> None:
    world = await executed()
    for data in (f"x:{world.sid.hex}:0", f"ag:x:{world.sid.hex}:1", f"ag:a:{world.sid.hex}:²"):
        assert (
            await world.a.flow.on_owner_decision(data, world.a.owner_user) == "Неизвестная команда"
        )
    assert await world.case(world.a) is None
    await world.press(world.a, "x")
    bot = world.a.bot_id
    assert (
        await world.disputes[bot].decide(f"o:{world.sid.hex}", ADMINS[bot]) == "Неизвестная команда"
    )
    assert (await world.case(world.a)).outcome is None


async def test_refunded_deposit_cannot_offer_a_pending_gift() -> None:
    world = await executed()
    await world.confirm_counterpart(world.a)
    await world.settle()
    assert await world.press(world.a, "f") == "Вы уже подтвердили выполнение"
    assert await deposit_state(world, world.b) is DepositState.REFUNDED
    await world.press(world.b, "x")
    await world.settle()
    await world.decide(world.b, "c")
    await world.settle()
    assert not world.claim_links(world.a)
