from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from envoy.domain.offer import Offer


class _IntentModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Propose(_IntentModel):
    kind: Literal["propose"] = "propose"
    offer: Offer


class AcceptIntent(_IntentModel):
    kind: Literal["accept"] = "accept"


class RejectIntent(_IntentModel):
    kind: Literal["reject"] = "reject"


class DeclineOffer(_IntentModel):
    kind: Literal["decline_offer"] = "decline_offer"
    issues: tuple[str, ...] = ()


class OffTopic(_IntentModel):
    kind: Literal["off_topic"] = "off_topic"


class OutsideOptions(_IntentModel):
    kind: Literal["outside_options"] = "outside_options"
    offer: Offer | None = Field(default=None, exclude_if=lambda value: value is None)


class Unclear(_IntentModel):
    kind: Literal["unclear"] = "unclear"
    missing: tuple[str, ...] = ()
    partial: dict[str, str] = Field(default_factory=dict)


type Intent = Annotated[
    Propose | AcceptIntent | RejectIntent | DeclineOffer | Unclear | OffTopic | OutsideOptions,
    Field(discriminator="kind"),
]
