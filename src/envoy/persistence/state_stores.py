from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime
from types import MappingProxyType
from typing import cast

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from envoy.app.ports import (
    BusinessChatProfile,
    Job,
    JobKind,
    LedgerStatus,
    SessionRecord,
    WidgetRef,
)
from envoy.crypto.aead import ContentCipher
from envoy.domain.ids import MandateId, OwnerId, SessionId
from envoy.domain.telegram import BusinessConnection
from envoy.mandate.ports import (
    Attestation,
    MandateNotFound,
    MandateStateError,
    MandateStatus,
    StoredMandate,
    check_signed_activation,
)
from envoy.mandate.schema import Mandate
from envoy.persistence.models import (
    BusinessChatRow,
    BusinessConnectionRow,
    LlmUsageRow,
    MandateRow,
    ProcessedUpdateRow,
    ScheduledJobRow,
    SessionRow,
)
from envoy.ports.clock import Clock, SystemClock
from envoy.ports.ids import IdGenerator

type Sessions = async_sessionmaker[AsyncSession]


class PgMandateStore:
    def __init__(
        self,
        sessions: Sessions,
        ids: IdGenerator,
        cipher: ContentCipher,
        master_key: bytes,
        clock: Clock | None = None,
    ) -> None:
        self._sessions = sessions
        self._ids = ids
        self._cipher = cipher
        self._key = master_key
        self._clock = clock or SystemClock()

    def _record(self, row: MandateRow) -> StoredMandate:
        body = self._cipher.decrypt(self._key, row.body_ciphertext, row.id.bytes)
        return StoredMandate(
            MandateId(row.id),
            OwnerId(row.owner_id),
            row.version,
            Mandate.model_validate_json(body),
            row.salt,
            cast(MandateStatus, row.status),
            row.signature,
            cast(Attestation, row.attestation),
            row.activated_at,
        )

    async def save_draft(self, owner: OwnerId, mandate: Mandate, salt: bytes) -> StoredMandate:
        identity = MandateId(self._ids.new_id())
        async with self._sessions.begin() as db:
            await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(str(owner)))))
            latest = await db.scalar(
                select(func.max(MandateRow.version)).where(MandateRow.owner_id == owner)
            )
            version = 1 + (latest or 0)
            versioned = mandate.model_copy(update={"version": version})
            body = versioned.model_dump_json().encode()
            db.add(
                MandateRow(
                    id=identity,
                    owner_id=owner,
                    version=version,
                    body_ciphertext=self._cipher.encrypt(self._key, body, identity.bytes),
                    salt=salt,
                    status="draft",
                    signature=None,
                )
            )
        return StoredMandate(identity, owner, version, versioned, salt, "draft")

    async def get(self, mandate_id: MandateId) -> StoredMandate:
        async with self._sessions() as db:
            row = await db.get(MandateRow, mandate_id)
            if row is None:
                raise MandateNotFound(str(mandate_id))
            return self._record(row)

    async def _transition(
        self, mandate_id: MandateId, status: MandateStatus, signature: bytes | None
    ) -> StoredMandate:
        async with self._sessions.begin() as db:
            if status == "active":
                owner = await db.scalar(
                    select(MandateRow.owner_id).where(MandateRow.id == mandate_id)
                )
                if owner is None:
                    raise MandateNotFound(str(mandate_id))
                await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(str(owner)))))
            row = await db.get(MandateRow, mandate_id, with_for_update=True)
            if row is None:
                raise MandateNotFound(str(mandate_id))
            if row.status != "draft":
                raise MandateStateError(f"Mandate is {row.status}")
            if status == "active":
                await db.execute(
                    update(MandateRow)
                    .where(MandateRow.owner_id == row.owner_id, MandateRow.status == "active")
                    .values(status="superseded")
                )
                row.signature = signature
                row.activated_at = self._clock.now()
            row.status = status
            record = self._record(row)
        return replace(record, status=status, signature=signature)

    async def activate(self, mandate_id: MandateId, signature: bytes) -> StoredMandate:
        return await self._transition(mandate_id, "active", signature)

    async def activate_signed(
        self,
        owner: OwnerId,
        mandate_id: MandateId,
        expected_version: int | None,
        signature: bytes,
    ) -> StoredMandate:
        async with self._sessions.begin() as db:
            return await self.activate_version_in(
                db, owner, mandate_id, expected_version, signature
            )

    async def activate_version_in(
        self,
        db: AsyncSession,
        owner: OwnerId,
        mandate_id: MandateId,
        expected_version: int | None,
        signature: bytes,
        *,
        attestation: Attestation = "owner",
    ) -> StoredMandate:
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(str(owner)))))
        row = await db.get(MandateRow, mandate_id, with_for_update=True)
        if row is None:
            raise MandateNotFound(str(mandate_id))
        current_row = await db.scalar(
            select(MandateRow).where(MandateRow.owner_id == owner, MandateRow.status == "active")
        )
        now = self._clock.now()
        current = None if current_row is None else self._record(current_row)
        if current is not None and not current.effective_at(now):
            current = None
        draft = self._record(row)
        if not check_signed_activation(draft, current, owner, expected_version, signature):
            return draft
        if current_row is not None:
            current_row.status = "superseded"
        row.status = "active"
        row.signature = signature
        row.attestation = attestation
        row.activated_at = now
        await db.flush()
        return self._record(row)

    async def cancel(self, owner: OwnerId, mandate_id: MandateId) -> bool:
        async with self._sessions.begin() as db:
            return await self.cancel_in(db, owner, mandate_id)

    async def cancel_in(self, db: AsyncSession, owner: OwnerId, mandate_id: MandateId) -> bool:
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(str(owner)))))
        row = await db.get(MandateRow, mandate_id, with_for_update=True)
        if (
            row is None
            or row.owner_id != owner
            or row.status != "active"
            or not self._record(row).effective_at(self._clock.now())
        ):
            return False
        row.status = "cancelled"
        return True

    async def discard(self, mandate_id: MandateId) -> StoredMandate:
        return await self._transition(mandate_id, "discarded", None)

    async def active(self, owner: OwnerId) -> StoredMandate | None:
        async with self._sessions() as db:
            row = await db.scalar(
                select(MandateRow).where(
                    MandateRow.owner_id == owner, MandateRow.status == "active"
                )
            )
            current = None if row is None else self._record(row)
            return (
                current if current is not None and current.effective_at(self._clock.now()) else None
            )

    async def previous_week_schedule(self, owner: OwnerId) -> StoredMandate | None:
        now = self._clock.now()
        query = (
            select(MandateRow)
            .where(
                MandateRow.owner_id == owner,
                MandateRow.status.in_(("active", "superseded", "cancelled")),
            )
            .order_by(MandateRow.version.desc())
            .execution_options(yield_per=16)
        )
        async with self._sessions() as db:
            rows = await db.stream_scalars(query)
            async for row in rows:
                record = self._record(row)
                if record.has_previous_week_schedule(now):
                    return record
        return None


def _session(row: SessionRow) -> SessionRecord:
    return SessionRecord(
        id=SessionId(row.id),
        owner_id=OwnerId(row.owner_id),
        mandate_id=MandateId(row.mandate_id),
        connection_id=row.connection_id,
        counterpart_chat_id=row.counterpart_chat_id,
        owner_chat_id=row.owner_chat_id,
        topic_id=row.topic_id,
        deadline=row.deadline,
        closed_at=row.closed_at,
        agreed_at=row.agreed_at,
        dashboard_widget=_dashboard(row),
        shared_with=None if row.shared_with is None else SessionId(row.shared_with),
    )


def _dashboard(row: SessionRow) -> WidgetRef | None:
    if (
        row.dashboard_chat_id is None
        or row.dashboard_message_id is None
        or row.dashboard_version is None
        or row.dashboard_revision is None
    ):
        return None
    return WidgetRef(
        row.dashboard_chat_id,
        row.dashboard_message_id,
        row.dashboard_version,
        row.dashboard_revision,
    )


class PgSessionRepository:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions

    async def create(self, record: SessionRecord) -> None:
        async with self._sessions.begin() as db:
            db.add(
                SessionRow(
                    id=record.id,
                    owner_id=record.owner_id,
                    mandate_id=record.mandate_id,
                    connection_id=record.connection_id,
                    counterpart_chat_id=record.counterpart_chat_id,
                    owner_chat_id=record.owner_chat_id,
                    topic_id=record.topic_id,
                    deadline=record.deadline,
                    closed_at=record.closed_at,
                    agreed_at=record.agreed_at,
                    shared_with=record.shared_with,
                )
            )

    async def get(self, id: SessionId) -> SessionRecord | None:
        async with self._sessions() as db:
            row = await db.get(SessionRow, id)
            return None if row is None else _session(row)

    async def find_active(self, connection_id: str, chat_id: int) -> SessionRecord | None:
        async with self._sessions() as db:
            row = await db.scalar(
                select(SessionRow)
                .where(
                    SessionRow.connection_id == connection_id,
                    SessionRow.counterpart_chat_id == chat_id,
                    SessionRow.closed_at.is_(None),
                )
                .limit(1)
            )
            return None if row is None else _session(row)

    async def list_active(self, owner: OwnerId | None = None) -> list[SessionRecord]:
        statement = select(SessionRow).where(SessionRow.closed_at.is_(None))
        if owner is not None:
            statement = statement.where(SessionRow.owner_id == owner)
        async with self._sessions() as db:
            rows = await db.scalars(statement)
            return [_session(row) for row in rows]

    async def mark_closed(self, id: SessionId, at: datetime) -> None:
        async with self._sessions.begin() as db:
            await db.execute(
                update(SessionRow)
                .where(SessionRow.id == id, SessionRow.closed_at.is_(None))
                .values(closed_at=at)
            )

    async def mark_agreed(self, id: SessionId, at: datetime) -> None:
        async with self._sessions.begin() as db:
            await db.execute(
                update(SessionRow)
                .where(
                    SessionRow.id == id,
                    SessionRow.agreed_at.is_(None),
                    SessionRow.closed_at.is_(None),
                )
                .values(agreed_at=at)
            )

    async def mark_shared_agreed(self, first: SessionId, second: SessionId, at: datetime) -> None:
        async with self._sessions.begin() as db:
            rows = (
                await db.scalars(
                    select(SessionRow)
                    .where(SessionRow.id.in_((first, second)))
                    .order_by(SessionRow.id)
                    .with_for_update()
                )
            ).all()
            if len(rows) == 2 and all(row.closed_at is None for row in rows):
                for row in rows:
                    if row.agreed_at is None:
                        row.agreed_at = at

    async def set_dashboard_widget(self, session: SessionId, ref: WidgetRef) -> None:
        async with self._sessions.begin() as db:
            await db.execute(
                update(SessionRow)
                .where(SessionRow.id == session)
                .values(
                    dashboard_chat_id=ref.chat_id,
                    dashboard_message_id=ref.message_id,
                    dashboard_version=ref.version,
                    dashboard_revision=ref.revision,
                )
            )

    async def count_active(self, owner: OwnerId) -> int:
        async with self._sessions() as db:
            count = await db.scalar(
                select(func.count())
                .select_from(SessionRow)
                .where(SessionRow.owner_id == owner, SessionRow.closed_at.is_(None))
            )
            return int(count or 0)

    async def count_agreed_since(self, owner: OwnerId, since: datetime) -> int:
        async with self._sessions() as db:
            count = await db.scalar(
                select(func.count())
                .select_from(SessionRow)
                .where(SessionRow.owner_id == owner, SessionRow.agreed_at >= since)
            )
            return int(count or 0)


class PgBusinessConnectionRepository:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions

    async def upsert(self, connection: BusinessConnection) -> None:
        await self._save(connection, overwrite=True)

    async def insert_if_missing(self, connection: BusinessConnection) -> None:
        await self._save(connection, overwrite=False)

    async def _save(self, connection: BusinessConnection, *, overwrite: bool) -> None:
        values = {
            "id": connection.id,
            "owner_user_id": connection.owner_user_id,
            "user_chat_id": connection.user_chat_id,
            "rights": dict(connection.rights),
            "enabled": connection.enabled,
        }
        statement = insert(BusinessConnectionRow).values(**values)
        if overwrite:
            statement = statement.on_conflict_do_update(
                index_elements=[BusinessConnectionRow.id],
                set_={key: value for key, value in values.items() if key != "id"},
            )
        else:
            statement = statement.on_conflict_do_nothing(index_elements=[BusinessConnectionRow.id])
        async with self._sessions.begin() as db:
            await db.execute(statement)

    async def get(self, id: str) -> BusinessConnection | None:
        async with self._sessions() as db:
            row = await db.get(BusinessConnectionRow, id)
            if row is None:
                return None
            return BusinessConnection(
                row.id,
                row.owner_user_id,
                row.user_chat_id,
                MappingProxyType(dict(row.rights)),
                row.enabled,
            )

    async def has_enabled(self, user_id: int, *, require_reply: bool = False) -> bool:
        enabled = exists().where(
            BusinessConnectionRow.owner_user_id == user_id, BusinessConnectionRow.enabled
        )
        if require_reply:
            enabled = enabled.where(
                func.coalesce(BusinessConnectionRow.rights["can_reply"].as_boolean(), True)
            )
        async with self._sessions() as db:
            return bool(await db.scalar(select(enabled)))

    async def recent_chat(
        self, owner: int, chat_id: int, since: datetime
    ) -> BusinessConnection | None:
        query = (
            select(BusinessConnectionRow)
            .join(BusinessChatRow, BusinessChatRow.connection_id == BusinessConnectionRow.id)
            .where(
                BusinessConnectionRow.owner_user_id == owner,
                BusinessConnectionRow.enabled,
                func.coalesce(BusinessConnectionRow.rights["can_reply"].as_boolean(), True),
                BusinessChatRow.chat_id == chat_id,
                BusinessChatRow.last_incoming_at >= since,
            )
            .order_by(BusinessChatRow.last_incoming_at.desc(), BusinessConnectionRow.id.desc())
            .limit(1)
        )
        async with self._sessions() as db:
            row = await db.scalar(query)
            if row is None:
                return None
            return BusinessConnection(
                row.id, row.owner_user_id, row.user_chat_id, MappingProxyType(dict(row.rights))
            )

    async def touch_chat(
        self,
        connection_id: str,
        chat_id: int,
        at: datetime | None,
        *,
        username: str | None = None,
        first_name: str | None = None,
    ) -> None:
        statement = insert(BusinessChatRow).values(
            connection_id=connection_id,
            chat_id=chat_id,
            last_incoming_at=at,
            username=username,
            first_name=first_name,
        )
        incoming = statement.excluded.last_incoming_at
        async with self._sessions.begin() as db:
            await db.execute(
                statement.on_conflict_do_update(
                    index_elements=[BusinessChatRow.connection_id, BusinessChatRow.chat_id],
                    set_={
                        "last_incoming_at": func.coalesce(
                            incoming, BusinessChatRow.last_incoming_at
                        ),
                        "username": statement.excluded.username,
                        "first_name": func.coalesce(
                            statement.excluded.first_name, BusinessChatRow.first_name
                        ),
                    },
                    where=or_(
                        incoming.is_(None),
                        BusinessChatRow.last_incoming_at.is_(None),
                        BusinessChatRow.last_incoming_at <= incoming,
                    ),
                )
            )

    async def last_incoming_at(self, connection_id: str, chat_id: int) -> datetime | None:
        async with self._sessions() as db:
            row = await db.get(BusinessChatRow, (connection_id, chat_id))
            return None if row is None else row.last_incoming_at

    async def chat_username(self, connection_id: str, chat_id: int) -> str | None:
        return (await self.chat_profile(connection_id, chat_id)).username

    async def chat_profile(self, connection_id: str, chat_id: int) -> BusinessChatProfile:
        async with self._sessions() as db:
            row = await db.get(BusinessChatRow, (connection_id, chat_id))
            return (
                BusinessChatProfile()
                if row is None
                else BusinessChatProfile(row.username, row.first_name)
            )


class PgUpdateLedger:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions

    async def begin(self, update_id: int) -> LedgerStatus:
        async with self._sessions.begin() as db:
            inserted = await db.scalar(
                insert(ProcessedUpdateRow)
                .values(update_id=update_id, status="in_progress")
                .on_conflict_do_nothing()
                .returning(ProcessedUpdateRow.update_id)
            )
            if inserted is not None:
                return "new"
            status = await db.scalar(
                select(ProcessedUpdateRow.status).where(ProcessedUpdateRow.update_id == update_id)
            )
            return cast(LedgerStatus, status)

    async def complete(self, update_id: int) -> None:
        statement = insert(ProcessedUpdateRow).values(update_id=update_id, status="done")
        async with self._sessions.begin() as db:
            await db.execute(
                statement.on_conflict_do_update(
                    index_elements=[ProcessedUpdateRow.update_id], set_={"status": "done"}
                )
            )


def _job(row: ScheduledJobRow) -> Job:
    return Job(
        key=row.key,
        kind=cast(JobKind, row.kind),
        session=SessionId(row.session_id),
        run_at=row.run_at,
        payload=MappingProxyType(dict(row.payload)),
        paused=row.status == "paused",
        attempts=row.attempts,
        retry_at=row.retry_at,
        failure=row.failure,
    )


class PgScheduler:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions

    async def schedule(self, job: Job) -> None:
        payload: Mapping[str, object] = dict(job.payload)
        async with self._sessions.begin() as db:
            await db.execute(
                insert(ScheduledJobRow)
                .values(
                    key=job.key,
                    kind=job.kind,
                    session_id=job.session,
                    run_at=job.run_at,
                    payload=payload,
                    status="pending",
                )
                .on_conflict_do_nothing()
            )

    async def update_payload(self, job: Job) -> None:
        async with self._sessions.begin() as db:
            await db.execute(
                update(ScheduledJobRow)
                .where(ScheduledJobRow.key == job.key, ScheduledJobRow.status == "pending")
                .values(payload=dict(job.payload))
            )

    async def cancel(self, key: str) -> None:
        async with self._sessions.begin() as db:
            await db.execute(
                delete(ScheduledJobRow).where(
                    ScheduledJobRow.key == key,
                    ScheduledJobRow.status.in_(("pending", "paused", "failed")),
                )
            )

    async def set_paused(self, key: str, paused: bool) -> None:
        async with self._sessions.begin() as db:
            await db.execute(
                update(ScheduledJobRow)
                .where(
                    ScheduledJobRow.key == key,
                    ScheduledJobRow.status.in_(("pending", "paused")),
                )
                .values(status="paused" if paused else "pending")
            )

    async def due(self, now: datetime) -> list[Job]:
        eligible_at = func.coalesce(ScheduledJobRow.retry_at, ScheduledJobRow.run_at)
        async with self._sessions() as db:
            rows = await db.scalars(
                select(ScheduledJobRow)
                .where(ScheduledJobRow.status == "pending", eligible_at <= now)
                .order_by(eligible_at, ScheduledJobRow.key)
                .limit(32)
            )
            return [_job(row) for row in rows]

    async def fail(self, job: Job, error: str, retry_at: datetime | None) -> None:
        statement = update(ScheduledJobRow).where(
            ScheduledJobRow.key == job.key,
            ScheduledJobRow.status.in_(("pending", "paused")),
            ScheduledJobRow.attempts == job.attempts,
        )
        async with self._sessions.begin() as db:
            await db.execute(
                statement.values(
                    attempts=job.attempts + 1,
                    failure=error,
                    retry_at=retry_at,
                    status="failed" if retry_at is None else ScheduledJobRow.status,
                )
            )

    async def failed(self) -> list[Job]:
        async with self._sessions() as db:
            rows = await db.scalars(
                select(ScheduledJobRow)
                .where(ScheduledJobRow.status == "failed")
                .order_by(ScheduledJobRow.run_at, ScheduledJobRow.key)
                .limit(32)
            )
            return [_job(row) for row in rows]

    async def replay(self, key: str) -> bool:
        async with self._sessions.begin() as db:
            found = await db.scalar(
                update(ScheduledJobRow)
                .where(ScheduledJobRow.key == key, ScheduledJobRow.status == "failed")
                .values(status="pending", attempts=0, retry_at=None, failure=None)
                .returning(ScheduledJobRow.key)
            )
            return found is not None

    async def complete(self, key: str) -> None:
        async with self._sessions.begin() as db:
            await db.execute(
                update(ScheduledJobRow).where(ScheduledJobRow.key == key).values(status="done")
            )

    async def pending(self, session: SessionId, *, include_paused: bool = False) -> list[Job]:
        statuses = ("pending", "paused") if include_paused else ("pending",)
        async with self._sessions() as db:
            rows = await db.scalars(
                select(ScheduledJobRow)
                .where(ScheduledJobRow.session_id == session, ScheduledJobRow.status.in_(statuses))
                .order_by(ScheduledJobRow.run_at, ScheduledJobRow.key)
            )
            return [_job(row) for row in rows]


class PgUsageLedger:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions

    async def add(self, day: date, tokens: int) -> int:
        statement = insert(LlmUsageRow).values(day=day, tokens=tokens)
        async with self._sessions.begin() as db:
            total = await db.scalar(
                statement.on_conflict_do_update(
                    index_elements=[LlmUsageRow.day],
                    set_={"tokens": LlmUsageRow.tokens + statement.excluded.tokens},
                ).returning(LlmUsageRow.tokens)
            )
            return int(total or 0)
