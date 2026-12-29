from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from envoy.domain.ids import MandateId, OwnerId
from envoy.mandate.schema import DatetimeIssue, Mandate
from envoy.ports.clock import Clock, SystemClock
from envoy.ports.ids import IdGenerator

type MandateStatus = Literal["draft", "active", "superseded", "discarded", "cancelled"]
type Attestation = Literal["platform", "owner"]


class MandateNotFound(LookupError):
    pass


class MandateStateError(ValueError):
    pass


@dataclass(frozen=True)
class StoredMandate:
    id: MandateId
    owner: OwnerId
    version: int
    mandate: Mandate
    salt: bytes
    status: MandateStatus
    signature: bytes | None = None
    attestation: Attestation = "platform"
    activated_at: datetime | None = None

    @property
    def expires_at(self) -> datetime | None:
        if (
            self.activated_at is None
            or self.mandate.template != "meeting"
            or self.mandate.keep_across_weeks
            or self.mandate.calendar_schedule is not None
        ):
            return None
        zone = (
            ZoneInfo(self.mandate.meeting_timezone)
            if self.mandate.meeting_timezone is not None
            else next(
                issue.choices[0].tzinfo
                for issue in self.mandate.issues
                if isinstance(issue, DatetimeIssue)
            )
        )
        local = self.activated_at.astimezone(zone)
        monday = local.date() + timedelta(days=7 - local.weekday())
        return datetime.combine(monday, time.min, tzinfo=zone).astimezone(UTC)

    def effective_at(self, now: datetime) -> bool:
        expires = self.expires_at
        return self.status == "active" and (expires is None or now < expires)

    def has_previous_week_schedule(self, now: datetime) -> bool:
        if self.mandate.template != "meeting":
            return False
        issue = next(issue for issue in self.mandate.issues if isinstance(issue, DatetimeIssue))
        timezone = self.mandate.meeting_timezone
        zone = ZoneInfo(timezone) if timezone is not None else issue.choices[0].tzinfo
        today = now.astimezone(zone).date()
        monday = today - timedelta(days=today.weekday())
        previous = monday - timedelta(days=7)
        return any(previous <= slot.astimezone(zone).date() < monday for slot in issue.choices)


class MandateStore(Protocol):
    async def save_draft(self, owner: OwnerId, mandate: Mandate, salt: bytes) -> StoredMandate: ...
    async def activate(self, mandate_id: MandateId, signature: bytes) -> StoredMandate: ...
    async def discard(self, mandate_id: MandateId) -> StoredMandate: ...
    async def cancel(self, owner: OwnerId, mandate_id: MandateId) -> bool: ...
    async def get(self, mandate_id: MandateId) -> StoredMandate: ...
    async def active(self, owner: OwnerId) -> StoredMandate | None: ...
    async def previous_week_schedule(self, owner: OwnerId) -> StoredMandate | None: ...
    async def activate_signed(
        self,
        owner: OwnerId,
        mandate_id: MandateId,
        expected_version: int | None,
        signature: bytes,
    ) -> StoredMandate: ...


def check_signed_activation(
    record: StoredMandate,
    current: StoredMandate | None,
    owner: OwnerId,
    expected_version: int | None,
    signature: bytes,
) -> bool:
    if record.owner != owner:
        raise MandateStateError("not_owner")
    if record.status == "active" and record.signature == signature:
        return False
    if record.status != "draft":
        raise MandateStateError(f"Mandate is {record.status}")
    if (None if current is None else current.version) != expected_version:
        raise MandateStateError("stale_version")
    return True


class InMemoryMandateStore:
    def __init__(self, ids: IdGenerator, clock: Clock | None = None) -> None:
        self._ids = ids
        self._clock = clock or SystemClock()
        self._records: dict[MandateId, StoredMandate] = {}

    async def save_draft(self, owner: OwnerId, mandate: Mandate, salt: bytes) -> StoredMandate:
        version = 1 + max(
            (record.version for record in self._records.values() if record.owner == owner),
            default=0,
        )
        record = StoredMandate(
            MandateId(self._ids.new_id()),
            owner,
            version,
            mandate.model_copy(update={"version": version}),
            salt,
            "draft",
        )
        self._records[record.id] = record
        return record

    async def get(self, mandate_id: MandateId) -> StoredMandate:
        try:
            return self._records[mandate_id]
        except KeyError:
            raise MandateNotFound(str(mandate_id)) from None

    async def activate(self, mandate_id: MandateId, signature: bytes) -> StoredMandate:
        record = await self.get(mandate_id)
        if record.status != "draft":
            raise MandateStateError(f"Mandate is {record.status}")
        for other in list(self._records.values()):
            if other.owner == record.owner and other.status == "active":
                self._records[other.id] = replace(other, status="superseded")
        activated = replace(
            record, status="active", signature=signature, activated_at=self._clock.now()
        )
        self._records[mandate_id] = activated
        return activated

    async def activate_signed(
        self,
        owner: OwnerId,
        mandate_id: MandateId,
        expected_version: int | None,
        signature: bytes,
    ) -> StoredMandate:
        record = await self.get(mandate_id)
        now = self._clock.now()
        current = self._current(owner)
        effective = current if current is not None and current.effective_at(now) else None
        if not check_signed_activation(record, effective, owner, expected_version, signature):
            return record
        if current is not None:
            self._records[current.id] = replace(current, status="superseded")
        activated = replace(
            record, status="active", signature=signature, attestation="owner", activated_at=now
        )
        self._records[mandate_id] = activated
        return activated

    async def cancel(self, owner: OwnerId, mandate_id: MandateId) -> bool:
        current = await self.active(owner)
        if current is None or current.id != mandate_id:
            return False
        self._records[mandate_id] = replace(current, status="cancelled")
        return True

    async def discard(self, mandate_id: MandateId) -> StoredMandate:
        record = await self.get(mandate_id)
        if record.status != "draft":
            raise MandateStateError(f"Mandate is {record.status}")
        discarded = replace(record, status="discarded")
        self._records[mandate_id] = discarded
        return discarded

    def _current(self, owner: OwnerId) -> StoredMandate | None:
        return next(
            (
                record
                for record in self._records.values()
                if record.owner == owner and record.status == "active"
            ),
            None,
        )

    async def active(self, owner: OwnerId) -> StoredMandate | None:
        current = self._current(owner)
        return current if current is not None and current.effective_at(self._clock.now()) else None

    async def previous_week_schedule(self, owner: OwnerId) -> StoredMandate | None:
        now = self._clock.now()
        published = sorted(self._records.values(), key=lambda record: record.version, reverse=True)
        return next(
            (
                record
                for record in published
                if record.owner == owner
                and record.status in ("active", "superseded", "cancelled")
                and record.has_previous_week_schedule(now)
            ),
            None,
        )
