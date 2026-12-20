from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from envoy.domain.events import PartyRole
from envoy.domain.offer import Offer
from envoy.domain.session import SessionView
from envoy.locale import tr


@dataclass(frozen=True)
class Commitment:
    party: PartyRole
    text: str


def plan_commitments(
    offer: Offer, template: str, timezone_label: str = ""
) -> tuple[Commitment, ...]:
    suffix = f" {timezone_label}" if timezone_label else ""
    if template == "freelance":
        due = _moment(offer.values["due"])
        return (
            Commitment(
                "counterpart",
                tr(
                    "checklist.delivery_task", format=offer.values["format"], due=due, suffix=suffix
                ),
            ),
            Commitment("owner", tr("checklist.review_task")),
        )
    if template != "meeting":
        raise ValueError(f"Unsupported template {template}")
    place = offer.values["place"]
    when = _moment(offer.values["time"])
    return (
        Commitment("owner", tr("checklist.host_task", place=place, when=when, suffix=suffix)),
        Commitment(
            "counterpart", tr("checklist.guest_task", place=place, when=when, suffix=suffix)
        ),
    )


def _moment(value: object) -> str:
    return value.strftime("%d.%m.%Y %H:%M") if isinstance(value, datetime) else str(value)


def is_complete(view: SessionView, plan: Sequence[Commitment]) -> bool:
    return bool(plan) and all(
        (commitment.party, index) in view.commitments_done for index, commitment in enumerate(plan)
    )


def meeting_time(offer: Offer) -> datetime | None:
    time = offer.values.get("time")
    return time if isinstance(time, datetime) else None
