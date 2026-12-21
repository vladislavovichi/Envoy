from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from types import MappingProxyType
from typing import Literal, Protocol

from pydantic import JsonValue

from envoy.domain.ids import MandateId, OwnerId, SessionId
from envoy.domain.telegram import BusinessConnection
from envoy.security.widget_projection import SummaryRow

type LedgerStatus = Literal["new", "in_progress", "done"]
type JobKind = Literal[
    "escalation_timeout",
    "session_deadline",
    "commitment_reminder",
    "shared_meeting",
    "meeting_notice",
]


@dataclass(frozen=True)
class WidgetRef:
    chat_id: int
    message_id: int
    version: int
    revision: int


@dataclass(frozen=True)
class OwnerTarget:
    owner_id: OwnerId
    user_id: int
    chat_id: int
    thread_id: int | None


@dataclass(frozen=True)
class SummaryWidgetRef:
    target: OwnerTarget
    day: date
    ref: WidgetRef
    rows: tuple[SummaryRow, ...]


@dataclass(frozen=True)
class SessionRecord:
    id: SessionId
    owner_id: OwnerId
    mandate_id: MandateId
    connection_id: str
    counterpart_chat_id: int
    owner_chat_id: int
    topic_id: int | None
    deadline: datetime
    closed_at: datetime | None = None
    agreed_at: datetime | None = None
    dashboard_widget: WidgetRef | None = None
    shared_with: SessionId | None = None


class SessionRepository(Protocol):
    async def create(self, record: SessionRecord) -> None: ...
    async def get(self, id: SessionId) -> SessionRecord | None: ...
    async def find_active(self, connection_id: str, chat_id: int) -> SessionRecord | None: ...
    async def list_active(self, owner: OwnerId | None = None) -> list[SessionRecord]: ...
    async def count_active(self, owner: OwnerId) -> int: ...
    async def mark_closed(self, id: SessionId, at: datetime) -> None: ...
    async def mark_agreed(self, id: SessionId, at: datetime) -> None: ...
    async def mark_shared_agreed(
        self, first: SessionId, second: SessionId, at: datetime
    ) -> None: ...
    async def count_agreed_since(self, owner: OwnerId, since: datetime) -> int: ...
    async def set_dashboard_widget(self, session: SessionId, ref: WidgetRef) -> None: ...


class OwnerViewStore(Protocol):
    async def put_escalation(self, session: SessionId, cause: int, ref: WidgetRef) -> None: ...
    async def get_escalation(self, session: SessionId, cause: int) -> WidgetRef | None: ...
    async def find_escalation(
        self, chat_id: int, message_id: int
    ) -> tuple[SessionId, int] | None: ...
    async def put_summary(self, summary: SummaryWidgetRef) -> None: ...
    async def get_summary(self, owner: OwnerId, day: date) -> SummaryWidgetRef | None: ...
    async def find_summary(self, chat_id: int, message_id: int) -> SummaryWidgetRef | None: ...
    async def summary_delivered(self, owner: OwnerId, day: date) -> bool: ...
    async def mark_summary_delivered(self, owner: OwnerId, day: date) -> None: ...
    async def summary_topic(self, owner: OwnerId) -> int | None: ...
    async def set_summary_topic(self, owner: OwnerId, thread_id: int) -> None: ...


@dataclass(frozen=True)
class BusinessChatProfile:
    username: str | None = None
    first_name: str | None = None


class BusinessConnectionRepository(Protocol):
    async def upsert(self, connection: BusinessConnection) -> None: ...
    async def insert_if_missing(self, connection: BusinessConnection) -> None: ...
    async def get(self, id: str) -> BusinessConnection | None: ...
    async def has_enabled(self, user_id: int, *, require_reply: bool = False) -> bool: ...
    async def recent_chat(
        self, owner: int, chat_id: int, since: datetime
    ) -> BusinessConnection | None: ...

    async def touch_chat(
        self,
        connection_id: str,
        chat_id: int,
        at: datetime | None,
        *,
        username: str | None = None,
        first_name: str | None = None,
    ) -> None: ...
    async def last_incoming_at(self, connection_id: str, chat_id: int) -> datetime | None: ...
    async def chat_username(self, connection_id: str, chat_id: int) -> str | None: ...
    async def chat_profile(self, connection_id: str, chat_id: int) -> BusinessChatProfile: ...


class UpdateLedger(Protocol):
    async def begin(self, update_id: int) -> LedgerStatus: ...
    async def complete(self, update_id: int) -> None: ...


@dataclass(frozen=True)
class Job:
    key: str
    kind: JobKind
    session: SessionId
    run_at: datetime
    payload: Mapping[str, JsonValue] = field(default_factory=lambda: MappingProxyType({}))
    paused: bool = False
    attempts: int = 0
    retry_at: datetime | None = None
    failure: str | None = None

    @property
    def eligible_at(self) -> datetime:
        return self.retry_at or self.run_at


class Scheduler(Protocol):
    async def schedule(self, job: Job) -> None: ...
    async def update_payload(self, job: Job) -> None: ...

    async def cancel(self, key: str) -> None: ...
    async def set_paused(self, key: str, paused: bool) -> None: ...
    async def due(self, now: datetime) -> list[Job]: ...
    async def fail(self, job: Job, error: str, retry_at: datetime | None) -> None: ...
    async def failed(self) -> list[Job]: ...
    async def replay(self, key: str) -> bool: ...
    async def complete(self, key: str) -> None: ...
    async def pending(self, session: SessionId, *, include_paused: bool = False) -> list[Job]: ...
