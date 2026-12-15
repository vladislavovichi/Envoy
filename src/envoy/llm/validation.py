from envoy.domain.intent import Intent, OutsideOptions, Propose, Unclear
from envoy.domain.offer import Offer
from envoy.mandate.grid import CandidateGrid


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
    if "time" in grid.ids and "end" in values:
        clean["end"] = values["end"]
    offer = Offer(values=clean)
    return Propose(offer=offer) if grid.index_of(offer) is not None else OutsideOptions(offer=offer)
