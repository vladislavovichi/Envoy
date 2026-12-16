from envoy.domain.intent import Intent, OutsideOptions, Propose, Unclear
from envoy.domain.meeting import place_key
from envoy.domain.offer import Offer
from envoy.mandate.grid import CandidateGrid
from envoy.mandate.schema import PlaceIssue


def validate_intent(intent: Intent, grid: CandidateGrid) -> Intent:
    if not isinstance(intent, Propose):
        return intent
    values = intent.offer.values
    missing = tuple(issue_id for issue_id in grid.ids if issue_id not in values)
    if missing:
        wire_values = intent.offer.model_dump(mode="json")["values"]
        return Unclear(
            missing=missing,
            partial={key: str(wire_values[key]) for key in (*grid.ids, "end") if key in values},
        )
    clean = {issue_id: values[issue_id] for issue_id in grid.ids}
    for issue in grid.issues:
        place = clean[issue.id]
        if (
            not isinstance(issue, PlaceIssue)
            or not isinstance(place, str)
            or place in issue.choices
        ):
            continue
        key = place_key(place)
        matches = [choice for choice in issue.choices if place_key(choice) == key]
        if len(matches) == 1:
            clean[issue.id] = matches[0]
    if "time" in grid.ids and "end" in values:
        clean["end"] = values["end"]
    offer = Offer(values=clean)
    return Propose(offer=offer) if grid.index_of(offer) is not None else OutsideOptions(offer=offer)
