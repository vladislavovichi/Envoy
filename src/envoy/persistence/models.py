from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from envoy.app.meeting_preferences import MeetingPreferenceOverrides


class Base(DeclarativeBase):
    pass


class JournalRow(Base):
    __tablename__ = "journal_entries"
    session_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    prev_hash: Mapped[bytes] = mapped_column(LargeBinary)
    type: Mapped[str] = mapped_column(String(40))
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    author: Mapped[UUID] = mapped_column(Uuid)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    mandate_commitment: Mapped[bytes] = mapped_column(LargeBinary)
    entry_hash: Mapped[bytes] = mapped_column(LargeBinary)
    signature: Mapped[bytes] = mapped_column(LargeBinary)


class EntryKeyRow(Base):
    __tablename__ = "entry_keys"
    session_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    wrapped_key: Mapped[bytes] = mapped_column(LargeBinary)


class MandateRow(Base):
    __tablename__ = "mandates"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    owner_id: Mapped[UUID] = mapped_column(Uuid)
    version: Mapped[int] = mapped_column(Integer)
    body_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    salt: Mapped[bytes] = mapped_column(LargeBinary)
    status: Mapped[str] = mapped_column(String(16))
    signature: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    attestation: Mapped[str] = mapped_column(String(16), server_default="platform")
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("owner_id", "version"),)


class SessionRow(Base):
    __tablename__ = "sessions"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    owner_id: Mapped[UUID] = mapped_column(Uuid, index=True)
    mandate_id: Mapped[UUID] = mapped_column(Uuid)
    connection_id: Mapped[str] = mapped_column(String(128))
    counterpart_chat_id: Mapped[int] = mapped_column(BigInteger)
    owner_chat_id: Mapped[int] = mapped_column(BigInteger)
    topic_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    agreed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    shared_with: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    dashboard_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    dashboard_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    dashboard_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dashboard_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    __table_args__ = (Index("ix_sessions_chat", "connection_id", "counterpart_chat_id"),)


class BusinessConnectionRow(Base):
    __tablename__ = "business_connections"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(BigInteger)
    user_chat_id: Mapped[int] = mapped_column(BigInteger)
    rights: Mapped[dict[str, bool]] = mapped_column(JSON)
    enabled: Mapped[bool] = mapped_column(Boolean)


class BusinessChatRow(Base):
    __tablename__ = "business_chats"
    connection_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    last_incoming_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    username: Mapped[str | None] = mapped_column(String(32))
    first_name: Mapped[str | None] = mapped_column(String(160))


class ProcessedUpdateRow(Base):
    __tablename__ = "processed_updates"
    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    status: Mapped[str] = mapped_column(String(16))


class TelegramInboxRow(Base):
    __tablename__ = "telegram_inbox"
    position: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    bot_id: Mapped[int] = mapped_column(BigInteger)
    update_id: Mapped[int] = mapped_column(BigInteger)
    connection_id: Mapped[str | None] = mapped_column(String(128))
    chat_id: Mapped[int | None] = mapped_column(BigInteger)
    payload: Mapped[bytes | None] = mapped_column(LargeBinary)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    stop_candidate: Mapped[bool] = mapped_column(server_default=text("false"))
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure: Mapped[str | None] = mapped_column(String(100))
    terminal: Mapped[bool] = mapped_column(server_default=text("false"))
    __table_args__ = (
        UniqueConstraint("bot_id", "update_id"),
        Index(
            "ix_telegram_inbox_pending",
            "bot_id",
            "position",
            postgresql_where=text("payload IS NOT NULL"),
        ),
        Index(
            "ix_telegram_inbox_work",
            "bot_id",
            "stop_candidate",
            "position",
            postgresql_where=text("payload IS NOT NULL AND NOT terminal"),
        ),
        Index(
            "ix_telegram_inbox_dialog",
            "bot_id",
            "connection_id",
            "chat_id",
            "position",
            postgresql_where=text(
                "payload IS NOT NULL AND NOT terminal AND connection_id IS NOT NULL"
            ),
        ),
        Index(
            "ix_telegram_inbox_completed",
            "bot_id",
            "completed_at",
            postgresql_where=text("completed_at IS NOT NULL"),
        ),
    )


class TelegramDeliveryRow(Base):
    __tablename__ = "telegram_deliveries"
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    state: Mapped[str] = mapped_column(String(16))
    message_id: Mapped[int] = mapped_column(BigInteger)


class ScheduledJobRow(Base):
    __tablename__ = "scheduled_jobs"
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    kind: Mapped[str] = mapped_column(String(40))
    session_id: Mapped[UUID] = mapped_column(Uuid, index=True)
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure: Mapped[str | None] = mapped_column(String(100))
    __table_args__ = (
        Index(
            "ix_scheduled_jobs_eligible",
            text("coalesce(retry_at, run_at)"),
            "key",
            postgresql_where=text("status = 'pending'"),
        ),
    )


class LlmUsageRow(Base):
    __tablename__ = "llm_usage"
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    tokens: Mapped[int] = mapped_column(BigInteger)


class EscalationWidgetRow(Base):
    __tablename__ = "escalation_widgets"
    session_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    cause: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    chat_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(Integer)
    __table_args__ = (
        UniqueConstraint("chat_id", "message_id", name="uq_escalation_widgets_message"),
    )


class SummaryWidgetRow(Base):
    __tablename__ = "summary_widgets"
    owner_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger)
    chat_id: Mapped[int] = mapped_column(BigInteger)
    thread_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    message_id: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(Integer)
    rows: Mapped[list[Any]] = mapped_column(JSON)
    __table_args__ = (UniqueConstraint("chat_id", "message_id", name="uq_summary_widgets_message"),)


class OwnerSummaryRow(Base):
    __tablename__ = "owner_summaries"
    owner_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)


class OwnerSummaryTopicRow(Base):
    __tablename__ = "owner_summary_topics"
    owner_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    thread_id: Mapped[int] = mapped_column(BigInteger)


class PeerPinRow(Base):
    __tablename__ = "peer_pins"
    bot_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    owner_id: Mapped[UUID] = mapped_column(Uuid)
    owner_key: Mapped[bytes] = mapped_column(LargeBinary)
    agent_id: Mapped[UUID] = mapped_column(Uuid)
    agent_key: Mapped[bytes] = mapped_column(LargeBinary)
    revision: Mapped[int] = mapped_column(Integer)
    revoked: Mapped[bool] = mapped_column(Boolean)


class PeerKeyHistoryRow(Base):
    __tablename__ = "peer_key_history"
    bot_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    position: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    agent_key: Mapped[bytes] = mapped_column(LargeBinary)


class ProtocolSessionRow(Base):
    __tablename__ = "protocol_sessions"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    bot_id: Mapped[int] = mapped_column(BigInteger)
    peer_bot_id: Mapped[int] = mapped_column(BigInteger)
    owner_id: Mapped[UUID] = mapped_column(Uuid, index=True)
    closed: Mapped[bool] = mapped_column(Boolean)
    agreed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_due: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    body_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    __table_args__ = (Index("ix_protocol_sessions_pair", "bot_id", "peer_bot_id", "closed"),)


class ProtocolUpdateRow(Base):
    __tablename__ = "protocol_updates"
    bot_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)


class ProtocolNonceRow(Base):
    __tablename__ = "protocol_nonces"
    sender: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    nonce: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class ProtocolEvidenceRow(Base):
    __tablename__ = "protocol_evidence"
    session_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    bot_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    text_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)


class OwnerKeyRow(Base):
    recovery_key: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    __tablename__ = "owner_keys"
    owner_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    mandate_key_required: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    mandate_key_revision: Mapped[int] = mapped_column(Integer, server_default=text("0"))


class SigningChallengeRow(Base):
    __tablename__ = "signing_challenges"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[UUID] = mapped_column(Uuid, index=True)
    purpose: Mapped[str] = mapped_column(String(16))
    nonce: Mapped[bytes] = mapped_column(LargeBinary)
    bytes_to_sign: Mapped[bytes] = mapped_column(LargeBinary)
    context: Mapped[bytes] = mapped_column(LargeBinary)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    signature: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    result: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)


class OwnerDelegationRow(Base):
    __tablename__ = "owner_delegations"
    owner_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    agent_key: Mapped[bytes] = mapped_column(LargeBinary)
    body: Mapped[bytes] = mapped_column(LargeBinary)
    revoked: Mapped[bool] = mapped_column(Boolean)


class InvitationRow(Base):
    __tablename__ = "invitations"
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    session_id: Mapped[UUID] = mapped_column(Uuid, index=True)
    counterpart_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SessionRouteRow(Base):
    __tablename__ = "session_routes"
    session_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    route: Mapped[str] = mapped_column(String(64))


class AgentAuthorizationRow(Base):
    __tablename__ = "agent_authorizations"
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    bot_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)


class MandateCardSlotRow(Base):
    __tablename__ = "mandate_widget_slots"
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    position: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    selected: Mapped[bool] = mapped_column(Boolean)
    __table_args__ = (
        ForeignKeyConstraint(
            ("chat_id", "message_id"),
            ("mandate_widgets.chat_id", "mandate_widgets.message_id"),
            name="fk_mandate_widget_slots_widget",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "ends_at IS NULL OR starts_at < ends_at", name="mandate_widget_slots_valid_interval"
        ),
    )


class MandateCardRow(Base):
    __tablename__ = "mandate_widgets"
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    owner_id: Mapped[UUID] = mapped_column(Uuid)
    user_id: Mapped[int] = mapped_column(BigInteger)
    revision: Mapped[int] = mapped_column(Integer)
    draft_id: Mapped[UUID] = mapped_column(Uuid)
    issues: Mapped[list[Any]] = mapped_column(JSON)
    slots: Mapped[list[MandateCardSlotRow]] = relationship(
        lazy="joined", order_by=MandateCardSlotRow.position
    )


class ManagedBotTrustedUserRow(Base):
    __tablename__ = "managed_bot_trusted_users"
    owner_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    request_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    position: Mapped[int] = mapped_column(Integer)
    __table_args__ = (
        ForeignKeyConstraint(
            ("owner_id", "request_id"),
            ("managed_bots.owner_id", "managed_bots.request_id"),
            name="fk_managed_bot_trusted_users_bot",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "owner_id", "request_id", "position", name="uq_managed_bot_trusted_users_position"
        ),
    )


class ManagedBotRow(Base):
    __tablename__ = "managed_bots"
    owner_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    request_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    owner_user: Mapped[int] = mapped_column(BigInteger)
    secret: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    bot_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, unique=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    token: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    trusted_users: Mapped[list[ManagedBotTrustedUserRow]] = relationship(
        lazy="joined", order_by=ManagedBotTrustedUserRow.position
    )


class DepositRow(Base):
    __tablename__ = "deposits"
    session_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    payer: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    charge_id: Mapped[str] = mapped_column(String(64), unique=True)
    unreported: Mapped[bool] = mapped_column(Boolean)
    next_due: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    body_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)


class PaymentEventRow(Base):
    __tablename__ = "payment_events"
    provider_event_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    session_id: Mapped[UUID] = mapped_column(Uuid)


class StarsChargeRow(Base):
    __tablename__ = "stars_charges"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    payer: Mapped[int] = mapped_column(BigInteger)
    amount: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16))
    telegram_charge_id: Mapped[str | None] = mapped_column(String(256), nullable=True, unique=True)


class StarsGiftRow(Base):
    __tablename__ = "stars_gifts"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    recipient: Mapped[int] = mapped_column(BigInteger)
    gift_id: Mapped[str] = mapped_column(String(64))
    star_count: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DisputeRow(Base):
    __tablename__ = "disputes"
    session_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    claim_hash: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, unique=True)
    version: Mapped[int] = mapped_column(Integer)
    body_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)


class ReputationRow(Base):
    __tablename__ = "reputation_events"
    counterpart: Mapped[str] = mapped_column(String(96), primary_key=True)
    session_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AdminInviteRow(Base):
    __tablename__ = "admin_invites"
    digest: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    issuer_id: Mapped[int | None] = mapped_column(BigInteger)


class PersonalUserRow(Base):
    __tablename__ = "personal_users"
    app_access: Mapped[bool] = mapped_column(Boolean, server_default="false")
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    name: Mapped[str | None] = mapped_column(String(160))
    username: Mapped[str | None] = mapped_column(String(64))


class CailaModelRow(Base):
    __tablename__ = "caila_model_selection"
    __table_args__ = (CheckConstraint("id = 1", name="caila_model_selection_singleton"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    model: Mapped[str] = mapped_column(Text)


class SummarySettingsRow(Base):
    __tablename__ = "summary_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="summary_settings_singleton"),
        CheckConstraint("summary_hour BETWEEN 0 AND 23", name="summary_settings_hour_range"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    summary_enabled: Mapped[bool | None] = mapped_column(Boolean)
    summary_hour: Mapped[int | None] = mapped_column(Integer)


class PersonalAdminRow(Base):
    __tablename__ = "personal_admins"
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)


class SubscriptionRow(Base):
    __tablename__ = "personal_subscriptions"
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    balance: Mapped[int] = mapped_column(Integer)


class CalendarLinkRow(Base):
    __tablename__ = "personal_calendars"
    owner_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    credentials: Mapped[bytes] = mapped_column(LargeBinary)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class MeetingPreferencesRow(Base):
    __tablename__ = "meeting_preferences"
    owner_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    preferences: Mapped[MeetingPreferenceOverrides] = mapped_column(JSONB)


class MeetingBookingRow(Base):
    __tablename__ = "meeting_bookings"
    owner_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    session_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint("starts_at < ends_at", name="meeting_bookings_valid_interval"),
        Index("ix_meeting_bookings_owner_start", "owner_id", "starts_at"),
    )
