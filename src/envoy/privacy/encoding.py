from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from math import ceil, floor
from typing import Literal

from envoy.domain.canonical import encode
from envoy.ports.rng import Rng

SLOT_SET_SIZE = 24
PRICE_BITS = 12
MAX_PRICE_BINS = (1 << PRICE_BITS) - 1
FILLER_SIZE = 32

type PriceRole = Literal["seller", "buyer"]


def encode_slot(moment: datetime) -> bytes:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("Slot requires an aware datetime")
    return encode(["slot", moment.astimezone(UTC)])


def pad(items: Sequence[bytes], size: int, rng: Rng) -> list[bytes]:
    unique = list(dict.fromkeys(items))
    if len(unique) > size:
        raise ValueError(f"A set holds at most {size} items")
    filler = [encode(["filler", rng.token_bytes(FILLER_SIZE)]) for _ in range(size - len(unique))]
    return unique + filler


def _prefix(value: int, length: int) -> bytes:
    return encode(["prefix", length, value])


def lin_tzeng_one(value: int, bits: int) -> list[bytes]:
    return [
        _prefix(value >> (bits - length), length)
        for length in range(1, bits + 1)
        if (value >> (bits - length)) & 1
    ]


def lin_tzeng_zero(value: int, bits: int) -> list[bytes]:
    return [
        _prefix((value >> (bits - length)) | 1, length)
        for length in range(1, bits + 1)
        if not (value >> (bits - length)) & 1
    ]


def zopa_items(role: PriceRole, bin: int) -> list[bytes]:
    if not 0 <= bin < MAX_PRICE_BINS:
        raise ValueError("Price bin is outside the axis")
    if role == "buyer":
        return lin_tzeng_one(bin + 1, PRICE_BITS)
    return lin_tzeng_zero(bin, PRICE_BITS)


@dataclass(frozen=True)
class PriceAxis:
    minimum: float
    step: float
    bins: int

    def __post_init__(self) -> None:
        if not self.step > 0 or not 1 <= self.bins <= MAX_PRICE_BINS:
            raise ValueError("Price axis needs a positive step and a bounded number of bins")

    def seller_bin(self, reservation: float) -> int | None:
        index = ceil((reservation - self.minimum) / self.step - 1e-9)
        return None if index >= self.bins else max(index, 0)

    def buyer_bin(self, reservation: float) -> int | None:
        index = floor((reservation - self.minimum) / self.step + 1e-9)
        return None if index < 0 else min(index, self.bins - 1)
