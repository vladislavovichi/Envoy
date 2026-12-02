from envoy.payments.ports import (
    Charge,
    ChargeStatus,
    OperationStatus,
    ProviderCapabilities,
    Purpose,
    UnsupportedOperation,
)


class DisabledProvider:
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities()

    async def create_charge(self, key: bytes, payer: int, amount: int, purpose: Purpose) -> Charge:
        raise UnsupportedOperation("payments are disabled")

    async def get_status(self, charge_id: str) -> ChargeStatus:
        return ChargeStatus.absent

    async def refund(self, key: bytes, charge_id: str) -> ChargeStatus:
        raise UnsupportedOperation("payments are disabled")

    async def capture(self, key: bytes, charge_id: str) -> ChargeStatus:
        raise UnsupportedOperation("payments are disabled")

    async def payout(self, key: bytes, recipient: int, amount: int) -> OperationStatus:
        raise UnsupportedOperation("payments are disabled")

    async def cancel_subscription(self, key: bytes, subscription_id: str) -> OperationStatus:
        raise UnsupportedOperation("payments are disabled")
