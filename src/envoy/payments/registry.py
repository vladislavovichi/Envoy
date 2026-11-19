from envoy.payments.disabled import DisabledProvider
from envoy.payments.fake import FakeProvider
from envoy.payments.ports import Compensator, NoCompensator, PaymentProvider, PayoutCompensator
from envoy.payments.stars import StarsGiftCompensator, StarsProvider
from envoy.ports.registry import Registry


def _no_compensator(provider: PaymentProvider) -> Compensator:
    return NoCompensator()


payment_providers = Registry[PaymentProvider]()
payment_providers.register("disabled", DisabledProvider)
payment_providers.register("fake", FakeProvider)
payment_providers.register("stars", StarsProvider)

compensators = Registry[Compensator]()
compensators.register("none", _no_compensator)
compensators.register("payout", PayoutCompensator)
compensators.register("stars_gift", StarsGiftCompensator)
