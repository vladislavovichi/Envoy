from dataclasses import dataclass
from datetime import timedelta

from envoy.app.deposit_flow import DepositFlow
from envoy.app.deposit_ports import DepositRecord, InMemoryDepositRepository
from envoy.domain.ids import SessionId
from envoy.mandate.schema import Mandate
from envoy.payments.fake import ALL_GOODS, FakeProvider
from envoy.payments.ports import GoodsKind, NoCompensator, UnknownCharge
from envoy.protocol.envelope import decode_message
from envoy.protocol.machine import Phase
from tests.support.federation import Operator, Router, message_type, restart, two_operators


@dataclass
class Wallet:
    provider: FakeProvider
    repo: InMemoryDepositRepository
    flow: DepositFlow


@dataclass
class DepositFederation:
    router: Router
    a: Operator
    b: Operator
    wallets: dict[int, Wallet]
    sid: SessionId | None = None

    async def open(self) -> None:
        self.sid = await self.a.flow.open(self.b.bot_id, self.a.owner_id)
        await self.settle()

    async def settle(self) -> None:
        for _ in range(4):
            await self.router.settle()
            for wallet in self.wallets.values():
                await wallet.flow.publish()
        await self.router.settle()

    async def advance(self, delta: timedelta) -> None:
        steps = int(delta.total_seconds() // 30) + 1
        for _ in range(steps):
            await self.router.tick(30)
            for wallet in self.wallets.values():
                await wallet.flow.run_due(self.router.clock.now())
                await wallet.flow.publish()

    async def pending(self, operator: Operator) -> bool:
        return await operator.flow.pending_escalation(self.sid) is not None

    async def decide_all(self, approve: bool) -> None:
        for _ in range(4):
            for operator in (self.a, self.b):
                waiting = await operator.flow.pending_escalation(self.sid)
                if waiting is not None:
                    await operator.flow.resolve_signed(self.sid, waiting[0], approve)
                    await self.settle()

    async def approve_all(self) -> None:
        await self.decide_all(True)

    async def deposit(self, operator: Operator) -> DepositRecord | None:
        return await self.wallets[operator.bot_id].repo.get(self.sid, operator.owner_user)

    async def pay(self, operator: Operator) -> None:
        record = await self.deposit(operator)
        assert record is not None
        wallet = self.wallets[operator.bot_id]
        try:
            event = await wallet.provider.pay(record.charge_id, self.router.clock.now())
        except UnknownCharge:
            raise AssertionError("no invoice was created") from None
        await wallet.flow.on_payment_event(event)

    async def confirm_counterpart(self, operator: Operator) -> None:
        buttons = [
            button.data
            for _, markup in self.router.owner_messages.get(operator.owner_user, [])
            if markup is not None
            for row in markup.buttons
            for button in row
            if button.data.startswith("ag:f:")
        ]
        assert buttons, "no confirmation button was offered"
        await operator.flow.on_owner_decision(buttons[-1], operator.owner_user)

    async def phases(self) -> list[Phase]:
        return [(await operator.repo.get(self.sid)).phase for operator in (self.a, self.b)]

    def invoices(self) -> list[str]:
        return [charge for wallet in self.wallets.values() for charge in wallet.provider.charges]

    def movements(self) -> list[tuple[str, str]]:
        return [move for wallet in self.wallets.values() for move in wallet.provider.movements]

    def reject_reasons(self) -> list[str]:
        return [
            decode_message(text).envelope.body["reason"]
            for _, _, text in self.router.log
            if message_type(text) == "reject"
        ]

    def restart_b(self) -> None:
        wallet = self.wallets[self.b.bot_id]
        wallet.flow = DepositFlow(wallet.repo, wallet.provider, NoCompensator(), self.router.clock)
        self.b = restart(self.router, self.b, **_options(wallet))
        wallet.flow.subscribe(self.b.bot_id, self.b.flow.on_deposit)


def _options(wallet: Wallet) -> dict:
    return {"deposits": wallet.flow, "payment_provider": "fake"}


async def deposit_federation(
    a_mandate: Mandate, b_mandate: Mandate, goods: frozenset[GoodsKind] = ALL_GOODS
) -> DepositFederation:
    router, a, b = await two_operators(a_mandate, b_mandate)
    wallets: dict[int, Wallet] = {}
    operators = []
    for operator in (a, b):
        provider = FakeProvider(goods=goods)
        repo = InMemoryDepositRepository()
        flow = DepositFlow(repo, provider, NoCompensator(), router.clock)
        wallet = wallets[operator.bot_id] = Wallet(provider, repo, flow)
        rebuilt = restart(router, operator, **_options(wallet))
        flow.subscribe(rebuilt.bot_id, rebuilt.flow.on_deposit)
        operators.append(rebuilt)
    return DepositFederation(router, operators[0], operators[1], wallets)
