from datetime import timedelta
from uuid import uuid7

import pytest

from envoy.app.psi_flow import PrivacyNegotiation
from envoy.domain.events import ChecklistOpened
from envoy.domain.offer import Offer
from envoy.mandate.schema import Mandate
from envoy.ports.rng import SeededRng
from envoy.privacy.dh_psi import DhPsi
from envoy.protocol.envelope import decode_message
from envoy.protocol.machine import Phase
from tests.support.federation import (
    ManualPeer,
    message_type,
    mirrored_mandate,
    primary_mandate,
    restart,
    two_operators,
)
from tests.support.mandates import SLOTS

PSI_TYPES = ("psi_request", "psi_response", "psi_result")


def options() -> dict:
    return {"privacy": PrivacyNegotiation(DhPsi(), SeededRng(99))}


def calendar(base: Mandate, slots: list[int], on_no_slot: str = "fallback") -> Mandate:
    data = base.model_dump(mode="python")
    data["hard_constraints"] = [
        {"kind": "cmp", "issue": "time", "op": "in", "value": [SLOTS[i].isoformat() for i in slots]}
    ]
    data["privacy"] = {"psi_slots": True, "on_no_slot": on_no_slot}
    return Mandate.model_validate(data)


def freelance(seller: bool, reservation: int, blind: bool = True) -> Mandate:
    rising = [[1000, 0.0], [5000, 1.0]]
    falling = [[1000, 1.0], [5000, 0.0]]
    moments = [slot.timestamp() for slot in SLOTS[:3]]
    data = {
        "template": "freelance",
        "issues": [
            {"id": "price", "kind": "money", "minimum": "1000", "maximum": "5000", "step": "500"},
            {"id": "due", "kind": "datetime", "choices": [slot.isoformat() for slot in SLOTS[:3]]},
            {"id": "format", "kind": "enum", "choices": ["макет"]},
        ],
        "utility": {
            "weights": {"price": 0.8, "due": 0.1, "format": 0.1},
            "value_functions": {
                "price": {"points": rising if seller else falling},
                "due": {"points": [[moments[0], 0.5], [moments[-1], 1.0]]},
                "format": {"points": [[0, 1.0], [1, 0.0]]},
            },
        },
        "hard_constraints": [
            {
                "kind": "cmp",
                "issue": "price",
                "op": ">=" if seller else "<=",
                "value": str(reservation),
            }
        ],
        "reservation": {"minimum_utility": 0.0},
        "strategy": {"kind": "time_dependent", "params": {"beta": 2.0}},
        "limits": {"max_rounds": 16},
        "escalation": {"always": []},
    }
    if blind:
        data["privacy"] = {
            "blind_price": {"issue": "price", "minimum": "1000", "step": "500", "bins": 9}
        }
    return Mandate.model_validate(data)


async def start(router, a, b):
    sid = await a.flow.open(b.bot_id, a.owner_id)
    await router.settle()
    return sid


def sent(router, kind: str) -> list[dict]:
    return [
        decode_message(text).envelope.body
        for _, _, text in router.log
        if message_type(text) == kind
    ]


def offers(router) -> list[Offer]:
    return [
        Offer(values=dict(body["offer"]))
        for kind in ("propose", "counter")
        for body in sent(router, kind)
    ]


async def both(a, b, sid):
    return await a.repo.get(sid), await b.repo.get(sid)


async def test_private_calendars_meet_without_showing_other_slots() -> None:
    contexts = []

    async def choose(context):
        contexts.append(context)
        return 0

    router, a, b = await two_operators(
        calendar(primary_mandate(), [1, 3, 5]),
        calendar(mirrored_mandate(), [2, 3, 6]),
        choose_meeting_offer=choose,
        **options(),
    )
    sid = await start(router, a, b)
    left, right = await both(a, b, sid)
    assert (left.phase, right.phase) == (Phase.EXECUTING, Phase.EXECUTING)
    assert left.pinned_slot == right.pinned_slot == SLOTS[3]
    assert {offer.values["time"] for offer in offers(router)} == {SLOTS[3]}
    assert contexts
    for context in contexts:
        assert context["pinned_time"] == SLOTS[3].isoformat()
        assert all(option["terms"]["time"] == SLOTS[3].isoformat() for option in context["options"])
    assert [len(sent(router, kind)) for kind in PSI_TYPES] == [1, 1, 1]
    assert len(sent(router, "psi_request")[0]["points"]) == 24
    for operator, hidden in ((a, (2, 6)), (b, (1, 5))):
        events = await operator.journal.events(sid)
        dump = " ".join(event.model_dump_json() for event in events)
        for index in hidden:
            assert SLOTS[index].strftime("%Y-%m-%dT%H:%M") not in dump
        assert len([event for event in events if isinstance(event, ChecklistOpened)]) == 1


async def test_disjoint_calendars_fall_back_to_ordinary_offers() -> None:
    router, a, b = await two_operators(
        calendar(primary_mandate(), [1]), calendar(mirrored_mandate(), [2]), **options()
    )
    sid = await start(router, a, b)
    left, _ = await both(a, b, sid)
    assert sent(router, "psi_result")[0]["status"] == "empty"
    assert left.pinned_slot is None
    assert offers(router)


async def test_disjoint_calendars_reject_when_the_mandate_says_so() -> None:
    router, a, b = await two_operators(
        calendar(primary_mandate(), [1], "reject"), calendar(mirrored_mandate(), [2]), **options()
    )
    sid = await start(router, a, b)
    left, right = await both(a, b, sid)
    assert (left.phase, right.phase) == (Phase.CLOSED, Phase.CLOSED)
    assert sent(router, "reject")[0]["reason"] == "no_common_slot"
    assert not offers(router)


async def test_an_agent_without_the_capability_negotiates_as_before() -> None:
    router, a, b = await two_operators(
        calendar(primary_mandate(), list(range(len(SLOTS)))), mirrored_mandate(), **options()
    )
    sid = await start(router, a, b)
    left, right = await both(a, b, sid)
    assert (left.phase, right.phase) == (Phase.EXECUTING, Phase.EXECUTING)
    assert not [kind for kind in PSI_TYPES if sent(router, kind)]


@pytest.mark.parametrize("seller_first", [True, False])
async def test_blind_price_check_opens_negotiation_when_a_zone_exists(seller_first: bool) -> None:
    mandates = (freelance(True, 2000), freelance(False, 3000))
    first, second = mandates if seller_first else mandates[::-1]
    router, a, b = await two_operators(first, second, **options())
    sid = await start(router, a, b)
    left, right = await both(a, b, sid)
    assert (left.phase, right.phase) == (Phase.EXECUTING, Phase.EXECUTING)
    assert sent(router, "psi_result") == [{"purpose": "zopa", "status": "matched", "slot": None}]
    agreed = left.offers[left.state.agreed]
    assert 2000 <= agreed.values["price"] <= 3000


async def test_blind_price_check_without_a_zone_ends_before_any_offer() -> None:
    router, a, b = await two_operators(freelance(True, 4000), freelance(False, 2500), **options())
    sid = await start(router, a, b)
    left, right = await both(a, b, sid)
    assert (left.phase, right.phase) == (Phase.CLOSED, Phase.CLOSED)
    assert sent(router, "reject")[0]["reason"] == "no_zopa"
    assert not offers(router)
    protocol = " ".join(str(decode_message(text).envelope.body) for _, _, text in router.log)
    assert "4000" not in protocol
    assert "2500" not in protocol


async def test_different_price_axes_skip_the_check() -> None:
    other = freelance(False, 3000).model_dump(mode="python")
    other["privacy"]["blind_price"]["bins"] = 8
    router, a, b = await two_operators(
        freelance(True, 2000), Mandate.model_validate(other), **options()
    )
    sid = await start(router, a, b)
    left, _ = await both(a, b, sid)
    assert sent(router, "psi_result")[0]["status"] == "aborted"
    assert left.phase is Phase.EXECUTING


@pytest.mark.parametrize("kind", PSI_TYPES)
async def test_a_lost_privacy_message_is_retransmitted(kind: str) -> None:
    router, a, b = await two_operators(
        calendar(primary_mandate(), [1, 3]), calendar(mirrored_mandate(), [3]), **options()
    )
    router.drop_next(lambda sender, chat, text: message_type(text) == kind)
    sid = await start(router, a, b)
    left, right = await both(a, b, sid)
    assert (left.phase, right.phase) == (Phase.EXECUTING, Phase.EXECUTING)
    assert left.pinned_slot == right.pinned_slot == SLOTS[3]


async def test_a_restart_during_the_run_abandons_it_without_a_second_request() -> None:
    router, a, b = await two_operators(
        calendar(primary_mandate(), [1, 3]), calendar(mirrored_mandate(), [3]), **options()
    )
    held: list = []
    router.drop_next(
        lambda sender, chat, text: message_type(text) == "psi_response"
        and not held.append((sender, chat, text))
    )
    sid = await a.flow.open(b.bot_id, a.owner_id)
    await router.pump()
    assert held
    a = restart(router, a, **options())
    router.route(*held[0], None)
    await router.settle()
    left, right = await both(a, b, sid)
    assert (left.phase, right.phase) == (Phase.EXECUTING, Phase.EXECUTING)
    assert sent(router, "psi_result")[0]["status"] == "aborted"
    assert (
        len(
            {
                decode_message(t).envelope.seq
                for _, _, t in router.log
                if message_type(t) == "psi_request"
            }
        )
        == 1
    )


async def test_a_silent_peer_in_the_privacy_step_times_out_to_offers() -> None:
    router, a, b = await two_operators(
        calendar(primary_mandate(), [1, 3]), calendar(mirrored_mandate(), [3]), **options()
    )
    for _ in range(40):
        router.drop_next(lambda sender, chat, text: message_type(text) == "psi_request")
    sid = await a.flow.open(b.bot_id, a.owner_id)
    await router.pump()
    assert (await a.repo.get(sid)).phase is Phase.PRIVACY
    router.clock.advance(timedelta(seconds=61))
    await a.flow.run_due(router.clock.now())
    assert (await a.repo.get(sid)).phase is Phase.NEGOTIATING
    assert [item.type for item in (await a.repo.get(sid)).outbox][-1] == "propose"


async def attack(*bodies: dict) -> tuple[list[str], Phase]:
    router, a, _ = await two_operators(
        calendar(primary_mandate(), [1, 3]), calendar(mirrored_mandate(), [3]), **options()
    )
    peer = ManualPeer(router)
    peer.send(a.bot_id, peer.hello())
    await router.pump()
    items = ["issue:datetime@1", "psi:dh-ristretto255@1", "privacy:slots@1"]
    peer.send(a.bot_id, peer.text("capabilities", {"items": items}))
    await router.pump()
    for body in bodies:
        peer.send(a.bot_id, peer.text("psi_request", body))
        await router.pump()
    reasons = [
        decode_message(text).envelope.body["reason"]
        for text in peer.inbox()
        if message_type(text) == "reject"
    ]
    session = await a.repo.get(peer.sid)
    return reasons, session.phase


def probe(count: int = 24) -> dict:
    items = [bytes([index]) for index in range(count)]
    sender = DhPsi().begin(items, uuid7(), "intersection", SeededRng(5))
    return {"purpose": "slots", "points": list(sender.request.points), "axis": None}


async def test_a_second_probe_is_refused() -> None:
    reasons, phase = await attack(probe(), probe())
    assert reasons == ["psi_limit"]
    assert phase is Phase.CLOSED


async def test_a_short_probe_set_is_refused() -> None:
    reasons, phase = await attack(probe(3))
    assert reasons == ["psi_invalid"]
    assert phase is Phase.CLOSED
