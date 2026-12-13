from envoy.domain.intent import Intent, OutsideOptions, Propose, Unclear
from envoy.domain.offer import Offer
from envoy.mandate.grid import CandidateGrid


def validate_intent(intent: Intent, grid: CandidateGrid) -> Intent:
    if not isinstance(intent, Propose):
        return intent
    values = intent.offer.values
    missing = tuple(
        issue_id
        for axis, issue_id in enumerate(grid.ids)
        if issue_id not in values or grid.position(axis, values[issue_id]) is None
    )
    if missing:
        if all(issue_id in values for issue_id in grid.ids):
            return OutsideOptions()
        wire_values = intent.offer.model_dump(mode="json")["values"]
        return Unclear(
            missing=missing,
            partial={key: str(wire_values[key]) for key in grid.ids if key not in missing},
        )
    clean = {issue_id: values[issue_id] for issue_id in grid.ids}
    if "time" in grid.ids and "end" in values:
        clean["end"] = values["end"]
    offer = Offer(values=clean)
    return Propose(offer=offer) if grid.index_of(offer) is not None else OutsideOptions()
