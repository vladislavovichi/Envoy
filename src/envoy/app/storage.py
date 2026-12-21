import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from envoy.app.admin_invites import AdminInvites, InMemoryAdminInvites
from envoy.app.agent_ports import InMemoryProtocolRepository, ProtocolRepository
from envoy.app.caila_models import CailaModelStore, InMemoryCailaModelStore
from envoy.app.delivery import DeliveryStore, MemoryDeliveryStore
from envoy.app.deposit_ports import DepositRepository, InMemoryDepositRepository
from envoy.app.dispute_ports import DisputeRepository, InMemoryDisputeRepository
from envoy.app.invitations import InMemoryInvitationRepository, InvitationRepository
from envoy.app.managed_bot_flow import (
    InMemoryManagedBotRepository,
    ManagedBotRepository,
)
from envoy.app.mandate_widget import InMemoryMandateCardStore, MandateCardStore
from envoy.app.meeting_bookings import InMemoryMeetingBookings, MeetingBookings
from envoy.app.meeting_preferences import InMemoryMeetingPreferences, MeetingPreferenceStore
from envoy.app.memory import (
    InMemoryBusinessConnectionRepository,
    InMemoryOwnerViewStore,
    InMemoryScheduler,
    InMemorySessionRepository,
    InMemoryUpdateLedger,
)
from envoy.app.owner_signing import InMemoryOwnerSigningStore, OwnerSigningStore
from envoy.app.personal_calendar import CalendarLinks, InMemoryCalendarLinks
from envoy.app.personal_plan import InMemorySubscriptions, Subscriptions
from envoy.app.ports import (
    BusinessConnectionRepository,
    OwnerViewStore,
    Scheduler,
    SessionRepository,
    UpdateLedger,
)
from envoy.app.reputation import (
    InMemoryReputationRepository,
    ReputationRepository,
)
from envoy.app.settings import Settings
from envoy.app.summary_settings import InMemorySummarySettings, SummarySettingsStore
from envoy.crypto.aead import ContentCipher
from envoy.journal.memory import InMemoryJournalStore, InMemoryKeyVault
from envoy.journal.ports import JournalCommitter, JournalStore, KeyVault
from envoy.llm.budget import InMemoryUsageLedger
from envoy.llm.ports import UsageLedger
from envoy.mandate.ports import InMemoryMandateStore, MandateStore
from envoy.observability.postgres import (
    collect_postgres_metrics,
    collect_work_metrics,
    observe_postgres,
)
from envoy.payments.stars import InMemoryStarsStore, StarsStore
from envoy.persistence.admin_invites import PgAdminInvites
from envoy.persistence.caila_model import PgCailaModelStore
from envoy.persistence.calendar_links import PgCalendarLinks
from envoy.persistence.delivery_repo import PgDeliveryStore
from envoy.persistence.dispute_repo import PgDisputeRepository
from envoy.persistence.invitation_repo import PgInvitationRepository
from envoy.persistence.journal_store import PgJournalStore
from envoy.persistence.key_registry import PgKeyRegistry
from envoy.persistence.key_vault import PgKeyVault
from envoy.persistence.managed_bot_repo import PgManagedBotRepository
from envoy.persistence.meeting_bookings import PgMeetingBookings
from envoy.persistence.meeting_preferences import PgMeetingPreferences
from envoy.persistence.owner_signing import PgOwnerSigningStore
from envoy.persistence.owner_views import PgMandateCardStore, PgOwnerViewStore
from envoy.persistence.payment_repo import PgDepositRepository
from envoy.persistence.protocol_repo import PgProtocolRepository
from envoy.persistence.reputation_repo import PgReputationRepository
from envoy.persistence.stars_repo import PgStarsStore
from envoy.persistence.state_stores import (
    PgBusinessConnectionRepository,
    PgMandateStore,
    PgScheduler,
    PgSessionRepository,
    PgUpdateLedger,
    PgUsageLedger,
)
from envoy.persistence.subscriptions import PgSubscriptions
from envoy.persistence.summary_settings import PgSummarySettings
from envoy.persistence.update_inbox import PgUpdateInbox
from envoy.ports.clock import Clock
from envoy.ports.ids import IdGenerator
from envoy.ports.registry import Registry
from envoy.protocol.delegation import InMemoryKeyRegistry, KeyRegistry
from envoy.telegram.inbox import MemoryUpdateInbox, UpdateInbox

type Resources = list[Callable[[], Awaitable[None]]]


@dataclass(frozen=True)
class Storage:
    store: JournalStore
    vault: KeyVault
    committer: JournalCommitter
    mandates: MandateStore
    sessions: SessionRepository
    connections: BusinessConnectionRepository
    ledger: UpdateLedger
    inbox: UpdateInbox
    scheduler: Scheduler
    delivery: DeliveryStore
    usage: UsageLedger
    owner_views: OwnerViewStore
    protocol: ProtocolRepository
    keys: KeyRegistry
    signing: OwnerSigningStore
    invitations: InvitationRepository
    mandate_cards: MandateCardStore
    managed: ManagedBotRepository
    deposits: DepositRepository
    stars: StarsStore
    disputes: DisputeRepository
    reputation: ReputationRepository
    subscriptions: Subscriptions
    calendar_links: CalendarLinks
    meeting_bookings: MeetingBookings
    admin_invites: AdminInvites
    meeting_preferences: MeetingPreferenceStore
    summary_settings: SummarySettingsStore
    caila_model: CailaModelStore
    check_database: Callable[[], Awaitable[bool]] | None = None
    collect_metrics: Callable[[], Awaitable[None]] | None = None


def stores_registry() -> Registry[Storage]:
    stores = Registry[Storage]()

    def memory(ids: IdGenerator, clock: Clock | None = None, **kwargs: object) -> Storage:
        vault = InMemoryKeyVault()
        store = InMemoryJournalStore(vault)
        mandates = InMemoryMandateStore(ids, clock)
        return Storage(
            store=store,
            vault=vault,
            committer=store,
            mandates=mandates,
            sessions=InMemorySessionRepository(),
            connections=InMemoryBusinessConnectionRepository(),
            ledger=InMemoryUpdateLedger(),
            inbox=MemoryUpdateInbox(),
            scheduler=InMemoryScheduler(),
            delivery=MemoryDeliveryStore(),
            usage=InMemoryUsageLedger(),
            owner_views=InMemoryOwnerViewStore(),
            protocol=InMemoryProtocolRepository(),
            keys=InMemoryKeyRegistry(),
            signing=InMemoryOwnerSigningStore(mandates),
            invitations=InMemoryInvitationRepository(),
            mandate_cards=InMemoryMandateCardStore(),
            managed=InMemoryManagedBotRepository(),
            deposits=InMemoryDepositRepository(),
            stars=InMemoryStarsStore(),
            disputes=InMemoryDisputeRepository(),
            reputation=InMemoryReputationRepository(),
            subscriptions=InMemorySubscriptions(),
            calendar_links=InMemoryCalendarLinks(),
            meeting_bookings=InMemoryMeetingBookings(),
            admin_invites=InMemoryAdminInvites(),
            meeting_preferences=InMemoryMeetingPreferences(),
            summary_settings=InMemorySummarySettings(),
            caila_model=InMemoryCailaModelStore(),
        )

    def postgres(
        settings: Settings,
        cipher: ContentCipher,
        ids: IdGenerator,
        resources: Resources,
        clock: Clock | None = None,
    ) -> Storage:
        if settings.database_url is None:
            raise ValueError("ENVOY_DATABASE_URL is required")
        engine = create_async_engine(settings.database_url.get_secret_value())
        observe_postgres(engine)
        resources.append(engine.dispose)
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def check_database() -> bool:
            async with engine.connect() as connection:
                result: object = await connection.scalar(text("SELECT 1"))
                return result == 1

        bot_prefix = (
            settings.bot_token.get_secret_value().partition(":")[0] if settings.bot_token else ""
        )
        bot_id = int(bot_prefix) if bot_prefix.isdecimal() else None

        async def collect_metrics() -> None:
            await asyncio.gather(
                collect_postgres_metrics(engine), collect_work_metrics(engine, bot_id)
            )

        master_key = bytes.fromhex(settings.master_key.get_secret_value())
        vault = PgKeyVault(sessions, master_key, cipher)
        store = PgJournalStore(sessions, vault)
        mandates = PgMandateStore(sessions, ids, cipher, master_key, clock)
        return Storage(
            store=store,
            vault=vault,
            committer=store,
            mandates=mandates,
            sessions=PgSessionRepository(sessions),
            connections=PgBusinessConnectionRepository(sessions),
            ledger=PgUpdateLedger(sessions),
            inbox=PgUpdateInbox(sessions, cipher, master_key),
            scheduler=PgScheduler(sessions),
            delivery=PgDeliveryStore(sessions),
            usage=PgUsageLedger(sessions),
            owner_views=PgOwnerViewStore(sessions),
            protocol=PgProtocolRepository(sessions, cipher, master_key),
            keys=PgKeyRegistry(sessions),
            signing=PgOwnerSigningStore(sessions, mandates),
            invitations=PgInvitationRepository(sessions),
            mandate_cards=PgMandateCardStore(sessions),
            managed=PgManagedBotRepository(sessions),
            deposits=PgDepositRepository(sessions, cipher, master_key),
            stars=PgStarsStore(sessions),
            disputes=PgDisputeRepository(sessions, cipher, master_key),
            reputation=PgReputationRepository(sessions),
            subscriptions=PgSubscriptions(sessions),
            calendar_links=PgCalendarLinks(sessions, cipher, master_key),
            meeting_bookings=PgMeetingBookings(sessions),
            admin_invites=PgAdminInvites(sessions),
            meeting_preferences=PgMeetingPreferences(sessions),
            summary_settings=PgSummarySettings(sessions),
            caila_model=PgCailaModelStore(sessions),
            check_database=check_database,
            collect_metrics=collect_metrics,
        )

    stores.register("memory", memory)
    stores.register("postgres", postgres)
    return stores
