from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import numpy as np

from envoy.domain.ids import SessionId
from envoy.mandate.compiler import CompiledMandate
from envoy.mandate.schema import BlindPrice
from envoy.ports.rng import Rng
from envoy.privacy.encoding import (
    PRICE_BITS,
    SLOT_SET_SIZE,
    PriceAxis,
    PriceRole,
    encode_slot,
    pad,
    zopa_items,
)
from envoy.privacy.ports import (
    InvalidPsiMessage,
    PsiMode,
    PsiRequest,
    PsiResponse,
    PsiSession,
    SetIntersection,
)
from envoy.protocol.bodies import PsiPurpose, PsiRequestBody, PsiResponseBody, PsiStatus

SUITE = "psi:dh-ristretto255@1"
ORDER: tuple[PsiPurpose, ...] = ("zopa", "slots")
SET_SIZES: dict[PsiPurpose, int] = {"zopa": PRICE_BITS, "slots": SLOT_SET_SIZE}
MODES: dict[PsiPurpose, PsiMode] = {"zopa": "cardinality", "slots": "intersection"}


@dataclass(frozen=True)
class PsiVerdict:
    purpose: PsiPurpose
    status: PsiStatus
    slot: datetime | None = None


def slot_issue(compiled: CompiledMandate) -> str:
    return next(issue.id for issue in compiled.grid.issues if issue.kind == "datetime")


def _acceptable(compiled: CompiledMandate) -> np.ndarray[Any, np.dtype[np.bool_]]:
    table = compiled.utility.table()
    return np.asarray(compiled.constraints.mask() & (table >= compiled.reservation - 1e-12))


def free_slots(compiled: CompiledMandate) -> tuple[datetime, ...]:
    grid = compiled.grid
    axis = grid.axis(slot_issue(compiled))
    others = tuple(other for other in range(len(grid.shape)) if other != axis)
    acceptable = _acceptable(compiled)
    best = np.where(acceptable, compiled.utility.table(), -1.0).max(axis=others)
    ranked = sorted(
        (-float(best[position]), position)
        for position in range(grid.shape[axis])
        if best[position] >= 0
    )
    values = (grid.value_at(axis, position) for _, position in ranked[:SLOT_SET_SIZE])
    return tuple(value for value in values if isinstance(value, datetime))


def _axis_label(blind: BlindPrice) -> str:
    return f"{blind.issue}|{blind.minimum.normalize():f}|{blind.step.normalize():f}|{blind.bins}"


def _price_role(compiled: CompiledMandate, axis: int) -> PriceRole:
    table = np.moveaxis(compiled.utility.table(), axis, 0)
    first = table[0].flat[0]
    last = table[-1].flat[0]
    return "seller" if last > first else "buyer"


def price_items(compiled: CompiledMandate, blind: BlindPrice) -> list[bytes]:
    grid = compiled.grid
    axis = grid.axis(blind.issue)
    others = tuple(other for other in range(len(grid.shape)) if other != axis)
    positions = np.flatnonzero(_acceptable(compiled).any(axis=others))
    if positions.size == 0:
        return []
    prices = grid.axis_numbers(axis)[positions]
    role = _price_role(compiled, axis)
    bins = PriceAxis(float(blind.minimum), float(blind.step), blind.bins)
    if role == "seller":
        index = bins.seller_bin(float(prices.min()))
    else:
        index = bins.buyer_bin(float(prices.max()))
    return [] if index is None else zopa_items(role, index)


class PrivacyNegotiation:
    def __init__(self, protocol: SetIntersection, rng: Rng) -> None:
        self._protocol = protocol
        self._rng = rng
        self._open: dict[tuple[int, SessionId], tuple[PsiPurpose, PsiSession]] = {}

    @staticmethod
    def capabilities(compiled: CompiledMandate) -> tuple[str, ...]:
        spec = compiled.privacy
        if spec is None:
            return ()
        purposes = [
            f"privacy:{purpose}@1"
            for purpose, enabled in (
                ("slots", spec.psi_slots),
                ("zopa", spec.blind_price is not None),
            )
            if enabled
        ]
        return (SUITE, *purposes) if purposes else ()

    def plan(self, compiled: CompiledMandate, negotiated: Sequence[str]) -> tuple[PsiPurpose, ...]:
        mine = self.capabilities(compiled)
        if SUITE not in negotiated or SUITE not in mine:
            return ()
        return tuple(
            purpose
            for purpose in ORDER
            if f"privacy:{purpose}@1" in negotiated and f"privacy:{purpose}@1" in mine
        )

    def _items(self, compiled: CompiledMandate, purpose: PsiPurpose) -> list[bytes]:
        if purpose == "slots":
            items = [encode_slot(moment) for moment in free_slots(compiled)]
        else:
            assert compiled.privacy is not None
            assert compiled.privacy.blind_price is not None
            items = price_items(compiled, compiled.privacy.blind_price)
        return pad(items, SET_SIZES[purpose], self._rng)

    @staticmethod
    def _axis(compiled: CompiledMandate, purpose: PsiPurpose) -> str | None:
        if purpose != "zopa":
            return None
        assert compiled.privacy is not None
        assert compiled.privacy.blind_price is not None
        return _axis_label(compiled.privacy.blind_price)

    def request(
        self, key: tuple[int, SessionId], compiled: CompiledMandate, purpose: PsiPurpose
    ) -> dict[str, Any]:
        session = self._protocol.begin(
            self._items(compiled, purpose), key[1], MODES[purpose], self._rng
        )
        self._open[key] = (purpose, session)
        return {
            "purpose": purpose,
            "points": list(session.request.points),
            "axis": self._axis(compiled, purpose),
        }

    def respond(
        self, sid: SessionId, compiled: CompiledMandate, body: PsiRequestBody
    ) -> dict[str, Any] | None:
        if body.axis != self._axis(compiled, body.purpose):
            return None
        response = self._protocol.respond(
            PsiRequest(body.points),
            self._items(compiled, body.purpose),
            sid,
            MODES[body.purpose],
            self._rng,
        )
        return {
            "purpose": body.purpose,
            "doubled": list(response.doubled),
            "own": list(response.own),
        }

    def complete(
        self, key: tuple[int, SessionId], compiled: CompiledMandate, body: PsiResponseBody
    ) -> PsiVerdict | None:
        opened = self._open.pop(key, None)
        if opened is None:
            return None
        purpose, session = opened
        if purpose != body.purpose:
            raise InvalidPsiMessage("response does not match the open run")
        outcome = self._protocol.finish(session, PsiResponse(body.doubled, body.own))
        if purpose == "zopa":
            return PsiVerdict(purpose, "matched" if outcome.size else "empty")
        for moment in free_slots(compiled):
            if encode_slot(moment) in outcome.items:
                return PsiVerdict(purpose, "matched", moment)
        return PsiVerdict(purpose, "empty")

    def forget(self, key: tuple[int, SessionId]) -> None:
        self._open.pop(key, None)
