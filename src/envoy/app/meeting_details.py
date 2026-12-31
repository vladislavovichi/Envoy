import re
from datetime import UTC, datetime, timedelta
from itertools import islice

from envoy.app.meeting_bookings import MeetingBookings
from envoy.domain.ids import OwnerId, SessionId
from envoy.domain.meeting import MAX_MEETING_MINUTES, meeting_title
from envoy.domain.offer import Offer
from envoy.locale import tr
from envoy.mandate.compiler import CompiledMandate
from envoy.mandate.schema import MAX_GRID_CELLS, Cmp, DatetimeIssue, Mandate


def suggested_meeting_title(offer: Offer) -> str:
    place = offer.values.get("place")
    if not isinstance(place, str) or not place.strip():
        return tr("meeting.title")
    if (
        "://" in place
        or place.lstrip().lower().startswith(("www.", "онлайн", "online"))
        or re.search(r"\b[\w.-]+\.[a-z]{2,}/", place, re.IGNORECASE)
    ):
        return tr("meeting.online_title")
    return meeting_title(tr("meeting.title_with_place", place=place)) or tr("meeting.title")


def offer_minutes(offer: Offer) -> int | None:
    start, end = offer.values.get("time"), offer.values.get("end")
    if isinstance(start, datetime) and isinstance(end, datetime):
        minutes, remainder = divmod(
            (end.astimezone(UTC) - start.astimezone(UTC)).total_seconds(), 60
        )
        if not remainder and 1 <= minutes <= MAX_MEETING_MINUTES:
            return int(minutes)
    return None


def with_offer_duration(offer: Offer, minutes: int) -> Offer:
    start = offer.values.get("time")
    if "end" in offer.values or not isinstance(start, datetime):
        return offer
    return Offer(values={**offer.values, "end": start.astimezone(UTC) + timedelta(minutes=minutes)})


async def meeting_starts(
    mandate: Mandate,
    now: datetime,
    bookings: MeetingBookings | None,
    owner: OwnerId,
    session: SessionId | None,
) -> tuple[datetime, ...]:
    windows = {
        start: end
        for issue in mandate.issues
        if isinstance(issue, DatetimeIssue) and issue.id == "time"
        for start, end in issue.end_times().items()
        if end is not None and end > now
    }
    if not windows:
        return ()
    starts = {now.replace(second=0, microsecond=0) + timedelta(minutes=1)}
    if bookings is not None:
        reserved = await bookings.busy(owner, (min(windows), max(windows.values())), session)
        starts.update(end for _, end in reserved)
    return tuple(sorted(starts))


def with_meeting_duration(
    mandate: Mandate, minutes: int, *, starts: tuple[datetime, ...] = ()
) -> Mandate:
    duration = timedelta(minutes=minutes)
    for issue in mandate.issues:
        if isinstance(issue, DatetimeIssue) and issue.id == "time":
            ends = issue.end_times()
            if starts:
                # Extend the grid only inside explicitly published windows.
                windows = iter(sorted((start, end) for start, end in ends.items() if end))
                window = next(windows, None)
                latest_end = None
                capacity = MAX_GRID_CELLS
                for other in mandate.issues:
                    if other != issue:
                        capacity //= other.size()
                extra: dict[datetime, datetime] = {}
                for start in sorted(set(starts)):
                    while window is not None and window[0] <= start:
                        latest_end = max(latest_end, window[1]) if latest_end else window[1]
                        window = next(windows, None)
                    if (
                        latest_end is not None
                        and latest_end.astimezone(UTC) - start.astimezone(UTC) >= duration
                    ):
                        if start not in ends:
                            extra[start] = latest_end
                        elif (end := ends[start]) is not None:
                            ends[start] = max(end, latest_end)
                ends.update(islice(extra.items(), max(0, capacity - len(ends))))
            excluded = [
                start.isoformat()
                for start, end in ends.items()
                if end is not None and end.astimezone(UTC) - start.astimezone(UTC) < duration
            ]
            time = issue.model_copy(
                update={
                    "choices": tuple(ends),
                    "ends": tuple(start.astimezone(UTC) + duration for start in ends),
                }
            )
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


def meeting_decision_explanation(
    compiled: CompiledMandate, offer: Offer, *, accepted: bool
) -> str | None:
    """Summarize the selected terms for the owner using the compiled mandate."""
    if compiled.template != "meeting" or not compiled.constraints.is_feasible(offer):
        return None
    utility = compiled.utility.value(offer)
    if utility < compiled.reservation:
        return None
    return tr(
        "renderer.decision_accept" if accepted else "renderer.decision_counter",
        utility=round(utility * 100),
    )
