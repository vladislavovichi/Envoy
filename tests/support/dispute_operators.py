import re
from dataclasses import dataclass, field
from datetime import timedelta

from envoy.app.deposit_flow import DepositFlow
from envoy.app.deposit_ports import InMemoryDepositRepository
from envoy.app.dispute_flow import AdminArbiter, DisputeFlow
from envoy.app.dispute_ports import DisputeCase, InMemoryDisputeRepository
from envoy.app.reputation import InMemoryReputationRepository, ReputationBook
from envoy.execution.reputation import DecayingCounters
from envoy.payments.fake import FakeProvider
from envoy.payments.ports import PayoutCompensator
from envoy.ports.rng import SeededRng
from tests.integration.test_deposit_flow import with_deposit
from tests.support.deposit_operators import DepositFederation, Wallet
from tests.support.federation import (
    Operator,
    mirrored_mandate,
    primary_mandate,
    restart,
    two_operators,
)

ADMINS = {501: 9001, 502: 9002}
BOOKS: dict[int, ReputationBook] = {}
CLOCKS: dict[int, object] = {}
LINK = re.compile(r"https://t\.me/\S+")


@dataclass
class DisputeFederation(DepositFederation):
    disputes: dict[int, DisputeFlow] = field(default_factory=dict)
    cases: dict[int, InMemoryDisputeRepository] = field(default_factory=dict)

    async def agree_and_pay(self) -> None:
        await self.open()
        await self.approve_all()
        await self.pay(self.a)
        await self.pay(self.b)
        await self.settle()

    async def press(self, operator: Operator, action: str) -> str:
        data = f"ag:{action}:{self.sid.hex}:0"
        current = self.a if operator.bot_id == self.a.bot_id else self.b
        return await current.flow.on_owner_decision(data, current.owner_user)

    async def case(self, operator: Operator) -> DisputeCase | None:
        return await self.cases[operator.bot_id].get(self.sid)

    def admin_cards(self, operator: Operator) -> list:
        return self.router.owner_messages.get(ADMINS[operator.bot_id], [])

    async def decide(self, operator: Operator, choice: str, admin: int | None = None) -> str:
        user = ADMINS[operator.bot_id] if admin is None else admin
        return await self.disputes[operator.bot_id].decide(f"arb:{choice}:{self.sid.hex}", user)

    async def claim(self, operator: Operator, token: str, user: int) -> str:
        reply = await self.disputes[operator.bot_id].claim(token, user)
        await self.settle()
        return reply

    def claim_links(self, operator: Operator) -> list[str]:
        return [
            match
            for text, _ in self.router.owner_messages.get(operator.owner_user, [])
            for match in LINK.findall(text)
        ]

    async def advance_days(self, days: int) -> None:
        self.router.clock.advance(timedelta(days=days))
        for wallet in self.wallets.values():
            await wallet.flow.run_due(self.router.clock.now())
            await wallet.flow.publish()

    def restart_a(self) -> None:
        self.a = self._restarted(self.a)

    def restart_b(self) -> None:
        self.b = self._restarted(self.b)

    def _restarted(self, operator: Operator) -> Operator:
        bot = operator.bot_id
        wallet = self.wallets[bot]
        wallet.flow = DepositFlow(
            wallet.repo, wallet.provider, PayoutCompensator(wallet.provider), self.router.clock
        )
        self.disputes[bot] = _disputes(self.router, bot, self.cases[bot], wallet.flow)
        rebuilt = restart(self.router, operator, **_options(wallet, self.disputes[bot], bot))
        wallet.flow.subscribe(bot, rebuilt.flow.on_deposit)
        self.disputes[bot].subscribe(bot, rebuilt.flow.on_verdict)
        return rebuilt


def _disputes(router, bot_id: int, repo, deposits: DepositFlow) -> DisputeFlow:
    arbiter = AdminArbiter(router.sender(bot_id), ADMINS[bot_id])
    return DisputeFlow(repo, arbiter, deposits, router.clock, SeededRng(bot_id * 7))


def _options(wallet: Wallet, disputes: DisputeFlow, bot_id: int) -> dict:
    async def username() -> str:
        return f"envoy_{bot_id}_bot"

    return {
        "deposits": wallet.flow,
        "payment_provider": "fake",
        "disputes": disputes,
        "bot_username": username,
        "reputation": BOOKS.setdefault(
            bot_id,
            ReputationBook(
                InMemoryReputationRepository(), DecayingCounters(timedelta(days=90)), CLOCKS[bot_id]
            ),
        ),
    }


async def dispute_federation() -> DisputeFederation:
    router, a, b = await two_operators(
        with_deposit(primary_mandate()), with_deposit(mirrored_mandate())
    )
    BOOKS.clear()
    CLOCKS.update({a.bot_id: router.clock, b.bot_id: router.clock})
    wallets: dict[int, Wallet] = {}
    disputes: dict[int, DisputeFlow] = {}
    cases: dict[int, InMemoryDisputeRepository] = {}
    operators = []
    for operator in (a, b):
        bot = operator.bot_id
        provider = FakeProvider()
        repo = InMemoryDepositRepository()
        flow = DepositFlow(repo, provider, PayoutCompensator(provider), router.clock)
        wallet = wallets[bot] = Wallet(provider, repo, flow)
        cases[bot] = InMemoryDisputeRepository()
        disputes[bot] = _disputes(router, bot, cases[bot], flow)
        rebuilt = restart(router, operator, **_options(wallet, disputes[bot], bot))
        flow.subscribe(bot, rebuilt.flow.on_deposit)
        disputes[bot].subscribe(bot, rebuilt.flow.on_verdict)
        operators.append(rebuilt)
    return DisputeFederation(
        router, operators[0], operators[1], wallets, disputes=disputes, cases=cases
    )
