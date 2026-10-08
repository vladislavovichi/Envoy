from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from envoy.domain.offer import Offer
from envoy.mandate.schema import DepositPolicy
from envoy.payments.ports import GoodsKind, ProviderCapabilities

PHYSICAL_TEMPLATES = frozenset({"purchase", "exchange"})
DEADLINE_GRACE = timedelta(days=2)
FULFILMENT_GRACE = timedelta(days=30)
MOMENT_ISSUES = ("due", "time")


def goods_for(template: str) -> GoodsKind:
    return "physical_goods" if template in PHYSICAL_TEMPLATES else "digital_service"


@dataclass(frozen=True)
class DepositTerms:
    provider: str
    amount: int
    goods: GoodsKind

    def capabilities(self) -> tuple[str, str]:
        return f"deposit:{self.provider}@1", f"deposit-amount:{self.amount}@1"

    def agreed(self, negotiated: Sequence[str]) -> bool:
        return set(self.capabilities()) <= set(negotiated)


def offered_terms(
    policy: DepositPolicy | None,
    template: str,
    provider: str,
    capabilities: ProviderCapabilities,
) -> DepositTerms | None:
    if policy is None or policy.required == "never":
        return None
    if provider not in (policy.provider, policy.fallback):
        return None
    goods = goods_for(template)
    if goods not in capabilities.goods:
        return None
    if not capabilities.min_amount <= policy.amount <= capabilities.max_amount:
        return None
    return DepositTerms(provider, policy.amount, goods)


def deposit_is_mandatory(policy: DepositPolicy | None) -> bool:
    return policy is not None and policy.required == "always" and policy.fallback != "disabled"


def hold_deadline(policy: DepositPolicy, offer: Offer, now: datetime) -> datetime:
    moments = (offer.values.get(issue) for issue in MOMENT_ISSUES)
    moment = next((value for value in moments if isinstance(value, datetime)), now)
    grace = DEADLINE_GRACE if policy.hold_until == "deadline" else FULFILMENT_GRACE
    return max(moment, now) + grace
