from datetime import timedelta
from uuid import UUID

from envoy.app.deposit_flow import DepositFlow
from envoy.app.deposit_ports import DepositRecord, InMemoryDepositRepository
from envoy.domain.ids import SessionId
from envoy.payments.fake import FakeProvider
from envoy.payments.ports import PayoutCompensator, Purpose, UnknownCharge
from envoy.ports.clock import FixedClock
from tests.support.sessions import T0

SID = SessionId(UUID("01936d1c-7b5a-7c3e-8f00-0000000000d1"))
PAYER = 7
VICTIM = 8
PURPOSE = Purpose("Залог", "При срыве вы получите подарок, а не возврат.", "digital_service")


class SimulatedCrash(BaseException):
    pass


class World:
    def __init__(self) -> None:
        self.clock = FixedClock(T0)
        self.repo = InMemoryDepositRepository()
        self.provider = FakeProvider()
        self.payer = PAYER
        self.flow = self._build(self.repo, self.provider)

    def _build(self, repo, provider) -> DepositFlow:
        return DepositFlow(repo, provider, PayoutCompensator(provider), self.clock)

    def restart(self) -> None:
        self.flow = self._build(self.repo, self.provider)

    async def open(self, amount: int = 50) -> DepositRecord:
        now = self.clock.now()
        return await self.flow.open(
            SID,
            PAYER,
            amount,
            PURPOSE,
            payment_deadline=now + timedelta(minutes=15),
            hold_deadline=now + timedelta(days=7),
        )

    async def record(self) -> DepositRecord | None:
        return await self.repo.get(SID, PAYER)

    async def pay(self) -> None:
        record = await self.record()
        if record is None:
            return
        try:
            event = await self.provider.pay(record.charge_id, self.clock.now())
        except UnknownCharge:
            return
        await self.flow.on_payment_event(event)

    async def deliver_payments(self) -> None:
        for event in list(self.provider.events.values()):
            await self.flow.on_payment_event(event)


class _Crashing:
    def __init__(self, inner, world: CrashingWorld, names: tuple[str, ...]) -> None:
        self._inner = inner
        self._world = world
        self._names = names

    def __getattr__(self, name: str):
        attribute = getattr(self._inner, name)
        if name not in self._names:
            return attribute

        async def wrapped(*args, **kwargs):
            result = await attribute(*args, **kwargs)
            self._world.tick()
            return result

        return wrapped


class CrashingWorld(World):
    def __init__(self) -> None:
        self._countdown: int | None = None
        super().__init__()

    def _build(self, repo, provider) -> DepositFlow:
        guarded_repo = _Crashing(repo, self, ("save",))
        guarded = _Crashing(
            provider,
            self,
            ("create_charge", "get_status", "refund", "capture", "payout"),
        )
        return DepositFlow(guarded_repo, guarded, PayoutCompensator(guarded), self.clock)

    def crash_after(self, operations: int) -> None:
        self._countdown = operations

    def tick(self) -> None:
        if self._countdown is None:
            return
        self._countdown -= 1
        if self._countdown <= 0:
            self._countdown = None
            raise SimulatedCrash

    def heal(self) -> None:
        self._countdown = None
        self.provider._faults.clear()
