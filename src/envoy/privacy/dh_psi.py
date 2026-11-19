from collections.abc import Sequence
from dataclasses import dataclass, field
from hashlib import sha512
from uuid import UUID

import rbcl

from envoy.domain.canonical import encode
from envoy.ports.registry import Registry
from envoy.ports.rng import Rng
from envoy.privacy.ports import (
    InvalidPsiMessage,
    PsiMode,
    PsiOutcome,
    PsiRequest,
    PsiResponse,
    PsiSession,
    SetIntersection,
)

DOMAIN = "envoy/psi/1"
POINT_SIZE = 32
IDENTITY = bytes(POINT_SIZE)


@dataclass
class DhPsiSession:
    request: PsiRequest
    mode: PsiMode
    items: tuple[bytes, ...] = field(repr=False)
    secret: bytes | None = field(repr=False)


def _scalar(rng: Rng) -> bytes:
    return bytes(rbcl.crypto_core_ristretto255_scalar_reduce(rng.token_bytes(64)))


def _hash_to_group(item: bytes, sid: UUID) -> bytes:
    return bytes(
        rbcl.crypto_core_ristretto255_from_hash(sha512(encode([DOMAIN, sid, item])).digest())
    )


def _multiply(secret: bytes, point: bytes) -> bytes:
    return bytes(rbcl.crypto_scalarmult_ristretto255(secret, point))


def _checked(points: Sequence[bytes], size: int) -> None:
    if len(points) != size or not points:
        raise InvalidPsiMessage("unexpected number of points")
    if len(set(points)) != len(points):
        raise InvalidPsiMessage("duplicate points")
    for point in points:
        if (
            len(point) != POINT_SIZE
            or point == IDENTITY
            or not rbcl.crypto_core_ristretto255_is_valid_point(point)
        ):
            raise InvalidPsiMessage("invalid group element")


def _shuffled[T](items: Sequence[T], rng: Rng) -> list[T]:
    return sorted(items, key=lambda _: rng.token_bytes(16))


class DhPsi:
    def begin(self, items: Sequence[bytes], sid: UUID, mode: PsiMode, rng: Rng) -> DhPsiSession:
        secret = _scalar(rng)
        ordered = tuple(_shuffled(tuple(dict.fromkeys(items)), rng))
        points = tuple(_multiply(secret, _hash_to_group(item, sid)) for item in ordered)
        return DhPsiSession(PsiRequest(points), mode, ordered, secret)

    def respond(
        self,
        request: PsiRequest,
        items: Sequence[bytes],
        sid: UUID,
        mode: PsiMode,
        rng: Rng,
    ) -> PsiResponse:
        unique = tuple(dict.fromkeys(items))
        _checked(request.points, len(unique))
        secret = _scalar(rng)
        doubled = [_multiply(secret, point) for point in request.points]
        if mode == "cardinality":
            doubled = _shuffled(doubled, rng)
        own = [_multiply(secret, _hash_to_group(item, sid)) for item in _shuffled(unique, rng)]
        return PsiResponse(tuple(doubled), tuple(own))

    def finish(self, session: PsiSession, response: PsiResponse) -> PsiOutcome:
        if not isinstance(session, DhPsiSession) or session.secret is None:
            raise InvalidPsiMessage("session is not open")
        secret, session.secret = session.secret, None
        size = len(session.request.points)
        _checked(response.doubled, size)
        _checked(response.own, size)
        theirs = {_multiply(secret, point) for point in response.own}
        matched = [point in theirs for point in response.doubled]
        if session.mode == "cardinality":
            return PsiOutcome(sum(matched), frozenset())
        items = frozenset(item for item, found in zip(session.items, matched, strict=True) if found)
        return PsiOutcome(len(items), items)


set_intersections = Registry[SetIntersection]()
set_intersections.register("dh_ristretto255", DhPsi)
