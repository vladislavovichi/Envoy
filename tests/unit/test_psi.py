from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from envoy.ports.rng import SeededRng
from envoy.privacy.dh_psi import DhPsi
from envoy.privacy.encoding import (
    PRICE_BITS,
    SLOT_SET_SIZE,
    PriceAxis,
    encode_slot,
    lin_tzeng_one,
    lin_tzeng_zero,
    pad,
    zopa_items,
)
from envoy.privacy.ports import InvalidPsiMessage, PsiMode, PsiRequest, PsiResponse

SID = UUID("018f0000-0000-7000-8000-000000000001")
OTHER = UUID("018f0000-0000-7000-8000-000000000002")


def run(
    mine: list[bytes], theirs: list[bytes], mode: PsiMode, size: int, sid: UUID = SID
) -> tuple[int, frozenset[bytes]]:
    protocol = DhPsi()
    sender = protocol.begin(pad(mine, size, SeededRng(1)), SID, mode, SeededRng(2))
    response = protocol.respond(
        sender.request, pad(theirs, size, SeededRng(3)), sid, mode, SeededRng(4)
    )
    outcome = protocol.finish(sender, response)
    return outcome.size, outcome.items


def test_intersection_reveals_exactly_the_common_items() -> None:
    size, items = run([b"a", b"b", b"c"], [b"c", b"d", b"b"], "intersection", 8)
    assert (size, items) == (2, frozenset({b"b", b"c"}))


def test_cardinality_reveals_only_the_count() -> None:
    size, items = run([b"a", b"b"], [b"b"], "cardinality", 8)
    assert (size, items) == (1, frozenset())


def test_a_foreign_session_id_breaks_every_match() -> None:
    assert run([b"a"], [b"a"], "intersection", 4, sid=OTHER) == (0, frozenset())


@pytest.mark.parametrize("count", [0, 1, 5, 24])
def test_message_sizes_do_not_depend_on_the_input(count: int) -> None:
    protocol = DhPsi()
    items = [bytes([index]) for index in range(count)]
    sender = protocol.begin(
        pad(items, SLOT_SET_SIZE, SeededRng(1)), SID, "intersection", SeededRng(2)
    )
    response = protocol.respond(
        sender.request,
        pad(items, SLOT_SET_SIZE, SeededRng(3)),
        SID,
        "intersection",
        SeededRng(4),
    )
    assert len(sender.request.points) == SLOT_SET_SIZE
    assert len(response.doubled) == len(response.own) == SLOT_SET_SIZE


def test_blinded_points_do_not_repeat_between_runs() -> None:
    protocol = DhPsi()
    first = protocol.begin([b"a"], SID, "intersection", SeededRng(1))
    second = protocol.begin([b"a"], SID, "intersection", SeededRng(2))
    assert first.request.points != second.request.points


def test_a_finished_session_cannot_be_reused() -> None:
    protocol = DhPsi()
    sender = protocol.begin([b"a"], SID, "intersection", SeededRng(1))
    response = protocol.respond(sender.request, [b"a"], SID, "intersection", SeededRng(2))
    protocol.finish(sender, response)
    with pytest.raises(InvalidPsiMessage):
        protocol.finish(sender, response)


@pytest.mark.parametrize(
    "points",
    [
        (b"\xff" * 32,),
        (bytes(32),),
        (b"short",),
        (),
    ],
)
def test_responder_rejects_invalid_points(points: tuple[bytes, ...]) -> None:
    with pytest.raises(InvalidPsiMessage):
        DhPsi().respond(PsiRequest(points), [b"a"], SID, "intersection", SeededRng(1))


def test_responder_rejects_duplicates_and_extra_items() -> None:
    protocol = DhPsi()
    sender = protocol.begin([b"a", b"b"], SID, "intersection", SeededRng(1))
    point = sender.request.points[0]
    with pytest.raises(InvalidPsiMessage):
        protocol.respond(
            PsiRequest((point, point)), [b"a", b"b"], SID, "intersection", SeededRng(2)
        )
    with pytest.raises(InvalidPsiMessage):
        protocol.respond(sender.request, [b"a"], SID, "intersection", SeededRng(2))


@pytest.mark.parametrize("damage", ["truncated", "foreign", "duplicate"])
def test_sender_rejects_a_damaged_response(damage: str) -> None:
    protocol = DhPsi()
    sender = protocol.begin([b"a", b"b"], SID, "intersection", SeededRng(1))
    good = protocol.respond(sender.request, [b"a", b"c"], SID, "intersection", SeededRng(2))
    broken = {
        "truncated": PsiResponse(good.doubled[:1], good.own),
        "foreign": PsiResponse(good.doubled, (b"\xff" * 32, good.own[1])),
        "duplicate": PsiResponse((good.doubled[0], good.doubled[0]), good.own),
    }[damage]
    with pytest.raises(InvalidPsiMessage):
        protocol.finish(sender, broken)


def test_slot_encoding_ignores_the_time_zone() -> None:
    moment = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    shifted = moment.astimezone(tz=__import__("datetime").timezone(timedelta(hours=3)))
    assert encode_slot(moment) == encode_slot(shifted)
    assert encode_slot(moment) != encode_slot(moment + timedelta(minutes=1))


def test_slot_encoding_requires_an_aware_datetime() -> None:
    with pytest.raises(ValueError, match="aware"):
        encode_slot(datetime(2026, 12, 1, 12, 0))


def test_padding_hides_the_real_size_and_refuses_overflow() -> None:
    assert len(pad([b"a"], 5, SeededRng(1))) == 5
    with pytest.raises(ValueError, match="at most"):
        pad([b"a", b"b"], 1, SeededRng(1))


@pytest.mark.parametrize(
    ("seller", "buyer"),
    [(0, 0), (0, 4094), (10, 9), (9, 10), (2047, 2048), (2048, 2047), (4094, 4094), (4094, 0)],
)
def test_lin_tzeng_sets_meet_exactly_when_a_zone_exists(seller: int, buyer: int) -> None:
    common = set(zopa_items("seller", seller)) & set(zopa_items("buyer", buyer))
    assert len(common) == (1 if seller <= buyer else 0)


def test_lin_tzeng_sets_are_bounded_by_the_bit_width() -> None:
    assert all(len(lin_tzeng_one(value, PRICE_BITS)) <= PRICE_BITS for value in range(4096))
    assert all(len(lin_tzeng_zero(value, PRICE_BITS)) <= PRICE_BITS for value in range(4096))


def test_price_axis_rounds_reservations_towards_safety() -> None:
    axis = PriceAxis(minimum=1000, step=100, bins=11)
    assert axis.seller_bin(1250) == 3
    assert axis.buyer_bin(1250) == 2
    assert axis.seller_bin(10) == 0
    assert axis.buyer_bin(10_000) == 10
    assert axis.seller_bin(10_000) is None
    assert axis.buyer_bin(10) is None


@pytest.mark.parametrize(("minimum", "step", "bins"), [(0, 0, 10), (0, 1, 0), (0, 1, 4096)])
def test_price_axis_bounds(minimum: int, step: int, bins: int) -> None:
    with pytest.raises(ValueError, match="axis"):
        PriceAxis(minimum=minimum, step=step, bins=bins)
