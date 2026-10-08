from uuid import UUID

from hypothesis import given, settings
from hypothesis import strategies as st

from envoy.ports.rng import SeededRng
from envoy.privacy.dh_psi import DhPsi
from envoy.privacy.encoding import PRICE_BITS, pad, zopa_items

SID = UUID("018f0000-0000-7000-8000-000000000003")
ITEMS = st.sets(st.binary(min_size=1, max_size=8), max_size=10)


@settings(max_examples=50, deadline=None)
@given(ITEMS, ITEMS, st.integers(0, 2**32))
def test_psi_matches_the_plain_intersection(
    mine: set[bytes], theirs: set[bytes], seed: int
) -> None:
    protocol = DhPsi()
    sender = protocol.begin(
        pad(sorted(mine), 12, SeededRng(seed)), SID, "intersection", SeededRng(1)
    )
    response = protocol.respond(
        sender.request,
        pad(sorted(theirs), 12, SeededRng(seed + 1)),
        SID,
        "intersection",
        SeededRng(2),
    )
    assert protocol.finish(sender, response).items == frozenset(mine & theirs)


@given(st.integers(0, 4094), st.integers(0, 4094))
def test_zone_comparison_is_exact_on_the_whole_axis(seller: int, buyer: int) -> None:
    left = zopa_items("seller", seller)
    right = zopa_items("buyer", buyer)
    assert len(left) <= PRICE_BITS
    assert len(set(left) & set(right)) == int(seller <= buyer)
