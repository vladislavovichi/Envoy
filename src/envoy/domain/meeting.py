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
    match = re.fullmatch(
        r"([0-9]{1,3})\s*(минут[ыа]?|мин\.?|час(?:а|ов)?|ч\.?|minutes?|mins?\.?|hours?|hrs?\.?)?",
        text.strip().lower(),
    )
    if match is None or not (bare_minutes or match[2]):
        return None
    amount = int(match[1])
    if match[2] and match[2].startswith(("ч", "h")):
        amount *= 60
    return amount if 1 <= amount <= MAX_MEETING_MINUTES else None
