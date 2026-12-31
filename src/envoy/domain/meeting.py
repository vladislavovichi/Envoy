import re
from typing import Annotated
from unicodedata import normalize

from pydantic import Field

DEFAULT_MEETING_MINUTES = 30
MAX_MEETING_MINUTES = 720
type MeetingMinutes = Annotated[int, Field(strict=True, ge=1, le=MAX_MEETING_MINUTES)]


def place_key(text: str) -> str:
    text = " ".join(text.split())
    if "://" in text or re.search(r"\b(?:www\.|[\w.-]+\.[a-z]{2,}/)", text, re.IGNORECASE):
        return text
    return normalize("NFC", text.casefold())


def meeting_title(text: str) -> str | None:
    return " ".join(text.split())[:120].strip() or None


def meeting_minutes(text: str, *, bare_minutes: bool = True) -> int | None:
    text = " ".join(text.lower().split()).removesuffix(".")
    named = {
        "четверть часа": 15,
        "полчаса": 30,
        "пол часа": 30,
        "час": 60,
        "один час": 60,
        "полтора часа": 90,
        "час с половиной": 90,
    }
    if text in named:
        return named[text]
    hours = r"(?:час(?:а|ов)?|ч\.?|hours?|hrs?\.?|h)"
    minutes = r"(?:минут[ыа]?|мин\.?|minutes?|mins?\.?|m|м)"
    compound = re.fullmatch(
        rf"(?:(\d{{1,2}})\s*{hours}|(?:один )?час)\s*(?:(?:и|and)\s+)?([0-5]?\d)\s*{minutes}", text
    )
    if compound:
        total = int(compound[1] or "1") * 60 + int(compound[2])
        return total if 1 <= total <= MAX_MEETING_MINUTES else None
    decimal = re.fullmatch(rf"([0-9]{{1,2}})[.,]([0-9]{{1,2}})\s*{hours}", text)
    if decimal:
        fraction, remainder = divmod(int(decimal[2].ljust(2, "0")) * 60, 100)
        total = int(decimal[1]) * 60 + fraction
        return total if not remainder and 1 <= total <= MAX_MEETING_MINUTES else None
    match = re.fullmatch(
        rf"([0-9]{{1,3}})\s*({minutes}|{hours})?",
        text,
    )
    if match is None or not (bare_minutes or match[2]):
        return None
    amount = int(match[1])
    if match[2] and match[2].startswith(("ч", "h")):
        amount *= 60
    return amount if 1 <= amount <= MAX_MEETING_MINUTES else None
