from envoy.domain.ids import OfferHash
from envoy.protocol.machine import (
    Cancel,
    DelegationLost,
    LocalOffer,
    LocalReject,
    NegotiationState,
    Opened,
    PeerOffer,
    PeerReject,
    Phase,
    PrivacyDone,
    Schedule,
    TimerFired,
    transition,
)

OFFER = OfferHash(b"o" * 32)


def private() -> NegotiationState:
    state = NegotiationState(role="coordinator", me=b"a", peer=b"b")
    return transition(state, Opened(private=True)).state


def test_a_private_opening_waits_in_the_privacy_phase() -> None:
    state = NegotiationState(role="coordinator", me=b"a", peer=b"b")
    result = transition(state, Opened(private=True))
    assert result.state.phase is Phase.PRIVACY
    assert result.effects == (Cancel("reply"), Schedule("privacy"))


def test_a_plain_opening_goes_straight_to_negotiation() -> None:
    state = NegotiationState(role="coordinator", me=b"a", peer=b"b")
    result = transition(state, Opened())
    assert result.state.phase is Phase.NEGOTIATING
    assert result.effects == (Cancel("reply"),)


def test_completion_and_timeout_both_continue_with_ordinary_offers() -> None:
    for event in (PrivacyDone(), TimerFired("privacy")):
        result = transition(private(), event)
        assert result.state.phase is Phase.NEGOTIATING
        assert Cancel("privacy") in result.effects


def test_no_offer_leaves_before_the_privacy_step_ends() -> None:
    result = transition(private(), LocalOffer(OFFER))
    assert result.state.phase is Phase.PRIVACY
    assert result.rejected == "privacy_pending"


def test_a_peer_offer_ends_the_privacy_step_implicitly() -> None:
    result = transition(private(), PeerOffer(OFFER, None, 1))
    assert result.state.phase is Phase.NEGOTIATING
    assert result.state.last_received is not None
    assert Cancel("privacy") in result.effects


def test_rejection_and_lost_delegation_close_the_session() -> None:
    for event in (LocalReject("no_zopa"), PeerReject("no_zopa"), DelegationLost()):
        result = transition(private(), event)
        assert result.state.phase is Phase.CLOSED
        assert Cancel("privacy") in result.effects


def test_a_late_privacy_event_changes_nothing() -> None:
    negotiating = transition(private(), PrivacyDone()).state
    result = transition(negotiating, TimerFired("privacy"))
    assert result.state == negotiating
    assert result.rejected is not None
