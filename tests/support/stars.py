from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from envoy.payments.stars import InMemoryStarsStore, StarsProvider
from envoy.ports.clock import FixedClock
from envoy.telegram.adapter import AiogramAdapter

STARS_NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
METHODS = {"create_charge": "sendInvoice", "refund": "refundStarPayment"}


class StarsHarness:
    def __init__(self, server, adapter: AiogramAdapter) -> None:
        self.server = server
        self.adapter = adapter
        self.clock = FixedClock(STARS_NOW)
        server.now = lambda: self.clock.now().timestamp()
        self.store = InMemoryStarsStore()
        self.provider = StarsProvider(adapter, self.store, self.clock)
        self._payments: dict[str, str] = {}

    async def pay(self, charge_id: str):
        if charge_id not in self._payments:
            self._payments[charge_id] = self.server.pay_invoice(charge_id)
        telegram_id = self._payments[charge_id]
        invoice = self.server.invoice(charge_id)
        return await self.provider.record_payment(
            charge_id, invoice["chat_id"], telegram_id, invoice["amount"], STARS_NOW
        )

    def unavailable(self, operation: str) -> None:
        self.server.fail_next(METHODS[operation], 500)

    def lose_response(self, operation: str) -> None:
        self.server.lose_next(METHODS[operation])

    def remote(self, operation: str) -> bool:
        return operation in METHODS

    @property
    def money_movements(self) -> list[tuple[str, str]]:
        refunds = [("refund", self.server.payload_of(item)) for item in self.server.refunds]
        captures = [
            ("capture", charge.id) for charge in self.store.charges() if charge.state == "captured"
        ]
        return refunds + captures


@asynccontextmanager
async def stars_harness(server) -> AsyncGenerator[StarsHarness]:
    adapter = AiogramAdapter("123456:TEST", server.base_url)
    try:
        yield StarsHarness(server, adapter)
    finally:
        await adapter.close()
