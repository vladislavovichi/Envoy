from envoy.domain.ids import OfferHash
from envoy.protocol.machine import (
    LocalDispute,
    NegotiationState,
    PeerDispute,
    Phase,
    Resolved,
    Send,
    transition,
)

OFFER = OfferHash(b"o" * 32)


def executing() -> NegotiationState:
    return NegotiationState(
        role="coordinator",
        me=b"a",
        peer=b"b",
        phase=Phase.EXECUTING,
        agreed=OFFER,
        decision="commit",
    )


def test_a_local_dispute_notifies_the_peer_once() -> None:
    result = transition(executing(), LocalDispute(OFFER))
    assert result.state.phase is Phase.DISPUTED
    assert result.effects == (Send("dispute", OFFER),)
    assert transition(result.state, LocalDispute(OFFER)).effects == ()


def test_a_dispute_about_another_offer_is_ignored() -> None:
    result = transition(executing(), LocalDispute(OfferHash(b"x" * 32)))
    assert result.state == executing()


def test_only_a_disputed_session_can_be_resolved() -> None:
    assert transition(executing(), Resolved()).state == executing()
    disputed = transition(executing(), PeerDispute(OFFER)).state
    resolved = transition(disputed, Resolved()).state
    assert resolved.phase is Phase.RESOLVED
    assert resolved.terminal
    assert transition(resolved, LocalDispute(OFFER)).state == resolved
