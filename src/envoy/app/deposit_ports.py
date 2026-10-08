from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol, cast
from uuid import UUID

from envoy.domain.canonical import decode, encode
from envoy.domain.ids import SessionId
from envoy.execution.deposit import Deposit, DepositState, PendingEffect, next_due
from envoy.payments.ports import Purpose


class StaleDeposit(Exception):
    pass


@dataclass(frozen=True)
class DepositRecord:
    sid: SessionId
    charge_id: str
    purpose: Purpose
    deposit: Deposit
    reported: DepositState | None = None
    version: int = 0

    @property
    def unreported(self) -> bool:
        return self.reported is not self.deposit.state


class DepositRepository(Protocol):
    async def get(self, sid: SessionId, payer: int) -> DepositRecord | None: ...
    async def by_charge(self, charge_id: str) -> DepositRecord | None: ...
    async def for_session(self, sid: SessionId) -> list[DepositRecord]: ...
    async def due(self, now: datetime) -> list[DepositRecord]: ...
    async def unreported(self) -> list[DepositRecord]: ...
    async def event_seen(self, event_id: str) -> bool: ...
    async def save(
        self, record: DepositRecord, *, event_id: str | None = None
    ) -> DepositRecord: ...


def encode_record(record: DepositRecord) -> bytes:
    deposit = record.deposit
    return encode(
        {
            "sid": record.sid,
            "charge_id": record.charge_id,
            "purpose": [record.purpose.title, record.purpose.description, record.purpose.goods],
            "payer": deposit.payer,
            "amount": deposit.amount,
            "payment_deadline": deposit.payment_deadline,
            "hold_deadline": deposit.hold_deadline,
            "state": deposit.state.value,
            "intent": deposit.intent,
            "victim": deposit.victim,
            "arbiter_deadline": deposit.arbiter_deadline,
            "compensation": deposit.compensation,
            "outbox": [
                [item.kind, item.number, item.next_at, item.attempts] for item in deposit.outbox
            ],
            "effects": deposit.effects,
            "reported": None if record.reported is None else record.reported.value,
            "version": record.version,
        }
    )


def decode_record(data: bytes) -> DepositRecord:
    raw = decode(data)
    title, description, goods = raw["purpose"]
    return DepositRecord(
        sid=SessionId(cast(UUID, raw["sid"])),
        charge_id=raw["charge_id"],
        purpose=Purpose(title, description, goods),
        deposit=Deposit(
            payer=raw["payer"],
            amount=raw["amount"],
            payment_deadline=raw["payment_deadline"],
            hold_deadline=raw["hold_deadline"],
            state=DepositState(raw["state"]),
            intent=raw["intent"],
            victim=raw["victim"],
            arbiter_deadline=raw["arbiter_deadline"],
            compensation=raw["compensation"],
            outbox=tuple(PendingEffect(*item) for item in raw["outbox"]),
            effects=raw["effects"],
        ),
        reported=None if raw["reported"] is None else DepositState(raw["reported"]),
        version=raw["version"],
    )


class InMemoryDepositRepository:
    def __init__(self) -> None:
        self._records: dict[tuple[SessionId, int], bytes] = {}
        self._events: set[str] = set()

    def _all(self) -> list[DepositRecord]:
        return [decode_record(data) for data in self._records.values()]

    async def get(self, sid: SessionId, payer: int) -> DepositRecord | None:
        data = self._records.get((sid, payer))
        return None if data is None else decode_record(data)

    async def by_charge(self, charge_id: str) -> DepositRecord | None:
        return next((item for item in self._all() if item.charge_id == charge_id), None)

    async def for_session(self, sid: SessionId) -> list[DepositRecord]:
        return [item for item in self._all() if item.sid == sid]

    async def due(self, now: datetime) -> list[DepositRecord]:
        return [
            item
            for item in self._all()
            if (moment := next_due(item.deposit)) is not None and moment <= now
        ]

    async def unreported(self) -> list[DepositRecord]:
        return [item for item in self._all() if item.unreported]

    async def event_seen(self, event_id: str) -> bool:
        return event_id in self._events

    async def save(self, record: DepositRecord, *, event_id: str | None = None) -> DepositRecord:
        key = (record.sid, record.deposit.payer)
        current = self._records.get(key)
        stored = 0 if current is None else decode_record(current).version
        if stored != record.version:
            raise StaleDeposit(str(record.sid))
        saved = replace(record, version=record.version + 1)
        self._records[key] = encode_record(saved)
        if event_id is not None:
            self._events.add(event_id)
        return saved
