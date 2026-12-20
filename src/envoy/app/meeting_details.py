from datetime import datetime, timedelta

from envoy.domain.meeting import MAX_MEETING_MINUTES, meeting_title
from envoy.domain.offer import Offer
from envoy.locale import tr
from envoy.mandate.schema import Cmp, DatetimeIssue, Mandate


def suggested_meeting_title(offer: Offer) -> str:
    place = offer.values.get("place")
    if not isinstance(place, str) or not place.strip():
        return tr("meeting.title")
    if "://" in place or place.lower().startswith(("www.", "онлайн", "online")):
        return tr("meeting.online_title")
    return meeting_title(tr("meeting.title_with_place", place=place)) or tr("meeting.title")


def offer_minutes(offer: Offer) -> int | None:
    start, end = offer.values.get("time"), offer.values.get("end")
    if isinstance(start, datetime) and isinstance(end, datetime):
        minutes, remainder = divmod((end - start).total_seconds(), 60)
        if not remainder and 1 <= minutes <= MAX_MEETING_MINUTES:
            return int(minutes)
    return None


def with_offer_duration(offer: Offer, minutes: int) -> Offer:
    start = offer.values.get("time")
    if "end" in offer.values or not isinstance(start, datetime):
        return offer
    return Offer(values={**offer.values, "end": start + timedelta(minutes=minutes)})


def with_meeting_duration(mandate: Mandate, minutes: int) -> Mandate:
    duration = timedelta(minutes=minutes)
    for issue in mandate.issues:
        if isinstance(issue, DatetimeIssue) and issue.id == "time":
            ends = issue.end_times()
            excluded = [
                start.isoformat()
                for start, end in ends.items()
                if end is not None and end - start < duration
            ]
            time = issue.model_copy(update={"ends": tuple(start + duration for start in ends)})
            constraints = mandate.hard_constraints
            if excluded:
                constraints = (
                    *constraints,
                    Cmp(kind="cmp", issue="time", op="not_in", value=excluded),
                )
            return mandate.model_copy(
                update={
                    "issues": tuple(time if item == issue else item for item in mandate.issues),
                    "hard_constraints": constraints,
                }
            )
    return mandate
