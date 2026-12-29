import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import partial
from hashlib import sha256
from typing import cast
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import UUID

import structlog
from aiohttp import web

from envoy.app.agent_flow import AgentFlow
from envoy.app.application import Application
from envoy.app.caila_models import CailaModels
from envoy.app.deposit_flow import DepositFlow
from envoy.app.dispute_flow import AdminArbiter, DisputeFlow
from envoy.app.jobs import ScheduledJobs
from envoy.app.journal import SessionJournal
from envoy.app.managed_bot_flow import (
    ManagedBotFlow,
    ManagedBotRecord,
    UpdateHandler,
)
from envoy.app.miniapp import OwnerApi, miniapp_static_path
from envoy.app.owner_view import OwnerView, TextOwnerView
from envoy.app.payment_updates import PaymentUpdates
from envoy.app.personal_calendar import CalendarSync
from envoy.app.personal_plan import PersonalAccess
from envoy.app.pipeline import (
    AgentWiring,
    Pipeline,
    PipelineConfig,
    Stores,
    TelegramSurface,
    assemble_pipeline,
)
from envoy.app.ports import (
    OwnerViewStore,
    SessionRepository,
)
from envoy.app.recovery import Recovery
from envoy.app.reputation import (
    ReputationBook,
)
from envoy.app.runtime import Runtime
from envoy.app.settings import Settings
from envoy.app.storage import Resources, Storage, stores_registry
from envoy.app.summary_settings import SummarySettings
from envoy.app.system_status import SnapshotReader, SystemStatus
from envoy.caila_service import caila_ready
from envoy.crypto.aead import ContentCipher
from envoy.crypto.keys import SigningKey
from envoy.domain.ids import AgentId, SessionId
from envoy.domain.telegram import BotMessageUpdate, ReplyMarkup, SentMessage, TextEntity, Update
from envoy.execution.reputation import DecayingCounters
from envoy.journal.chain import JournalAuthor
from envoy.journal.verifier import JournalVerifier
from envoy.llm.caila import CailaLanguageModel
from envoy.llm.ports import LanguageModel
from envoy.locale import tr
from envoy.observability.logging import configure_logging
from envoy.observability.metrics import metrics_server
from envoy.payments.registry import compensators, payment_providers
from envoy.payments.stars import StarsProvider
from envoy.payments.stars_api import StarsApi
from envoy.persistence.dialog_state import RedisDialogState
from envoy.ports.clock import Clock, FixedClock, SystemClock
from envoy.ports.ids import IdGenerator, SequentialIdGenerator, UuidV7Generator
from envoy.ports.registry import Registry, UnknownImplementation
from envoy.ports.rng import Rng, SeededRng, SystemRng
from envoy.protocol.delegation import fingerprint_description
from envoy.protocol.limits import ProtocolLimits
from envoy.telegram.adapter import AiogramAdapter
from envoy.telegram.formatting import heading_entities
from envoy.telegram.inbox import UpdateInbox
from envoy.telegram.memory import FakeTransport
from envoy.telegram.outbound import OutboundQueue, QueuedWidgetTransport
from envoy.telegram.ports import (
    BotManager,
    CallbackAnswerer,
    ManagedBotProfile,
    MessageEditor,
    MessageSender,
    SendRejected,
    UpdateSource,
    WidgetTransport,
)
from envoy.telegram.profile import load_profile
from envoy.widgets.owner_view import WidgetOwnerView

logger = structlog.get_logger()


@dataclass(frozen=True)
class ApplicationRegistries:
    stores: Registry[Storage]
    senders: Registry[MessageSender]
    sources: Registry[UpdateSource]
    surfaces: Registry[TelegramSurface]
    clocks: Registry[Clock]
    rngs: Registry[Rng]
    ids: Registry[IdGenerator]
    widgets: Registry[WidgetTransport] = field(default_factory=Registry[WidgetTransport])
    owner_views: Registry[OwnerView] = field(default_factory=Registry[OwnerView])


class QueuedSender:
    def __init__(self, queue: OutboundQueue, sender: MessageSender) -> None:
        self._queue = queue
        self._sender = sender

    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        reply_markup: ReplyMarkup | None = None,
        business_connection_id: str | None = None,
        thread_id: int | None = None,
        entities: tuple[TextEntity, ...] = (),
    ) -> SentMessage:
        if not entities and business_connection_id is None:
            entities = heading_entities(text)
        sent = await self._queue.submit(
            chat_id,
            text,
            reply_markup=reply_markup,
            business_connection_id=business_connection_id,
            thread_id=thread_id,
            entities=entities,
        )
        if structlog.contextvars.get_contextvars().get("trace_id") is not None:
            logger.info("bot_message_sent", message=text, message_id=sent.message_id)
        return sent

    async def edit_message(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: ReplyMarkup | None,
        entities: tuple[TextEntity, ...] = (),
    ) -> None:
        editor = self._sender
        if not isinstance(editor, MessageEditor):
            raise SendRejected("Message editing unavailable")
        await self._queue.call(
            chat_id,
            lambda: editor.edit_message(
                chat_id,
                message_id,
                text,
                reply_markup=reply_markup,
                entities=entities or heading_entities(text),
            ),
            replay_safe=True,
        )


def default_registries() -> ApplicationRegistries:
    senders = Registry[MessageSender]()
    senders.register("fake", lambda **_: FakeTransport())

    def aiogram(settings: Settings, resources: Resources, inbox: UpdateInbox) -> MessageSender:
        if settings.bot_token is None:
            raise ValueError("ENVOY_BOT_TOKEN is required")
        adapter = AiogramAdapter(
            settings.bot_token.get_secret_value(), settings.telegram_api_base, inbox
        )
        resources.append(adapter.close)
        return adapter

    senders.register("aiogram", aiogram)
    sources = Registry[UpdateSource]()
    surfaces = Registry[TelegramSurface]()
    widgets = Registry[WidgetTransport]()
    for name in ("fake", "aiogram"):
        sources.register(name, lambda sender: cast(UpdateSource, sender))
        surfaces.register(name, lambda sender: cast(TelegramSurface, sender))
        widgets.register(name, lambda sender: cast(WidgetTransport, sender))
    clocks = Registry[Clock]()
    clocks.register("system", SystemClock)
    clocks.register("fixed", FixedClock)
    rngs = Registry[Rng]()
    rngs.register("system", SystemRng)
    rngs.register("seeded", SeededRng)
    ids = Registry[IdGenerator]()
    ids.register("uuid7", UuidV7Generator)
    ids.register("sequential", SequentialIdGenerator)
    return ApplicationRegistries(
        stores_registry(),
        senders,
        sources,
        surfaces,
        clocks,
        rngs,
        ids,
        widgets,
        _owner_views_registry(),
    )


def _owner_views_registry() -> Registry[OwnerView]:
    views = Registry[OwnerView]()

    def text(text: TextOwnerView, **_: object) -> OwnerView:
        return text

    def widget(
        text: TextOwnerView,
        widgets: WidgetTransport,
        sessions: SessionRepository,
        store: OwnerViewStore,
        clock: Clock,
        settings: Settings,
    ) -> OwnerView:
        return WidgetOwnerView(widgets, text, sessions, store, clock, settings.widget_topic_links)

    views.register("text", text)
    views.register("widget", widget)
    return views


def _deposits(
    settings: Settings, storage: Storage, clock: Clock, stars: StarsApi | None
) -> DepositFlow | None:
    name = settings.payment_provider
    if name == "disabled":
        return None
    if name == "stars":
        if stars is None:
            raise ValueError('payment_provider = "stars" needs a Telegram transport with Stars')
        options = {"api": stars, "store": storage.stars, "clock": clock}
        provider = payment_providers.create(name, **options)
        compensator = compensators.create("stars_gift", **options)
    else:
        provider = payment_providers.create(name)
        compensator = compensators.create("none", provider=provider)
    return DepositFlow(storage.deposits, provider, compensator, clock)


def _agent_wiring(
    settings: Settings,
    storage: Storage,
    signing_key: SigningKey,
    clock: Clock,
    stars: StarsApi | None,
) -> AgentWiring | None:
    if not settings.agent_protocol:
        return None
    bot_id = settings.agent_bot_id
    if bot_id is None and settings.bot_token is not None:
        prefix = settings.bot_token.get_secret_value().split(":", 1)[0]
        bot_id = int(prefix) if prefix.isdigit() else None
    owner = settings.agent_owner_id
    if owner is None and len(settings.owner_ids) == 1:
        owner = next(iter(settings.owner_ids))
    if bot_id is None or owner is None:
        raise ValueError("Agent protocol needs agent_bot_id and agent_owner_id")
    limits = ProtocolLimits(
        per_sender_per_minute=settings.agent_sender_rate,
        per_pair_per_minute=settings.agent_pair_rate,
        per_session_per_minute=settings.agent_session_rate,
        retry_interval=timedelta(seconds=settings.agent_retry_seconds),
    )
    return AgentWiring(
        storage.protocol,
        storage.keys,
        storage.signing,
        signing_key,
        bot_id,
        owner,
        limits,
        _deposits(settings, storage, clock, stars),
        settings.payment_provider,
    )


def _deposit_tick(deposits: DepositFlow) -> Callable[[datetime], Awaitable[None]]:
    async def tick(now: datetime) -> None:
        await deposits.run_due(now)
        await deposits.publish()

    return tick


def _telegram_startup(
    settings: Settings,
    pipeline: Pipeline,
    surface: TelegramSurface,
    raw_sender: MessageSender,
    signing_key: SigningKey,
) -> list[Callable[[], Awaitable[None]]]:
    if isinstance(raw_sender, AiogramAdapter):
        profile = load_profile()
        if profile is None:
            return []
        description = profile.description
        if pipeline.agent_flow is not None:
            suffix = fingerprint_description(signing_key.public(), "")
            description = description[: 512 - len(suffix)].rstrip() + suffix
        commands = {"start": profile.commands.get("start", tr("profile.start_command"))}

        hooks: list[Callable[[], Awaitable[None]]] = [
            partial(_publish_telegram_setting, raw_sender.set_private_commands, commands),
            partial(_publish_telegram_setting, raw_sender.set_description, description),
        ]
        if settings.miniapp_url:
            hooks.insert(
                0,
                partial(
                    _publish_telegram_setting,
                    partial(raw_sender.set_menu_url, text=profile.menu_text),
                    settings.miniapp_url,
                ),
            )
        return hooks

    setter = getattr(surface, "set_description", None)
    if pipeline.agent_flow is None or setter is None:
        return []

    description = fingerprint_description(signing_key.public())

    async def publish() -> None:
        await setter(description)

    return [publish]


async def _publish_telegram_setting[T](setter: Callable[[T], Awaitable[None]], value: T) -> None:
    async with asyncio.timeout(5):
        await setter(value)


def _managed(
    settings: Settings,
    storage: Storage,
    pipeline: Pipeline,
    raw_sender: MessageSender,
    cipher: ContentCipher,
    signing_key: SigningKey,
    rng: Rng,
    clock: Clock,
    ticks: list[Callable[[datetime], Awaitable[None]]],
) -> ManagedBotFlow | None:
    factory = pipeline.agent_factory
    if factory is None or not hasattr(raw_sender, "request_managed_bot"):
        return None
    flows: dict[int, AgentFlow] = {}
    base = settings.telegram_api_base

    def clients(token: str, record: ManagedBotRecord) -> ManagedBotProfile:
        return AiogramAdapter(token, base, storage.inbox)

    def handlers(record: ManagedBotRecord, client: ManagedBotProfile) -> UpdateHandler:
        assert record.bot_id is not None
        bot_id = record.bot_id
        flow = factory(bot_id, record.owner_user, cast(MessageSender, client))
        flows[bot_id] = flow

        async def handle(update: Update) -> None:
            if isinstance(update, BotMessageUpdate):
                await flow.receive(replace(update, bot_id=bot_id))

        return handle

    async def tick(now: datetime) -> None:
        for flow in list(flows.values()):
            await flow.run_due(now)

    ticks.append(tick)
    return ManagedBotFlow(
        storage.managed,
        cast(BotManager, raw_sender),
        clients,
        handlers,
        cipher,
        bytes.fromhex(settings.master_key.get_secret_value()),
        rng,
        settings.owner_ids,
        signing_key.public().fingerprint(),
        is_admin=PersonalAccess(
            storage.subscriptions, settings.owner_ids, clock, storage.admin_invites
        ).is_admin,
    )


def _miniapp_view_url(settings: Settings, view: str) -> str | None:
    if settings.miniapp_port is None or settings.bot_token is None or not settings.miniapp_url:
        return None
    try:
        url = urlsplit(settings.miniapp_url)
    except ValueError:
        return None
    if url.scheme != "https" or not url.netloc:
        return None
    params = [
        (key, value) for key, value in parse_qsl(url.query, keep_blank_values=True) if key != "view"
    ]
    params.append(("view", view))
    return url._replace(query=urlencode(params), fragment="").geturl()


def _miniapp(
    settings: Settings,
    storage: Storage,
    pipeline: Pipeline,
    signing_key: SigningKey,
    agent: AgentId,
    clock: Clock,
    rng: Rng,
    resources: Resources,
    summary_settings: SummarySettings,
    caila_models: CailaModels | None,
    calendar: CalendarSync,
    system_status: SystemStatus,
) -> list[Callable[[], Awaitable[None]]]:
    if settings.miniapp_port is None or settings.bot_token is None:
        return []
    flow = pipeline.agent_flow
    api = OwnerApi(
        storage.signing,
        storage.mandates,
        clock,
        rng,
        settings.bot_token.get_secret_value(),
        settings.owner_ids,
        agent_key=signing_key.public().to_bytes(),
        agent_id=agent,
        bot_id=0 if flow is None else flow.bot_id,
        platform_signer=signing_key,
        meetings=pipeline.execution.upcoming,
        cancel_meeting=pipeline.processor.cancel_meeting,
        set_meeting_reminder=pipeline.processor.set_meeting_reminder,
        escalations=flow,
        access=PersonalAccess(
            storage.subscriptions, settings.owner_ids, clock, storage.admin_invites
        ),
        calendar_links=calendar,
        meeting_bookings=pipeline.stores.meeting_bookings,
        meeting_preferences=storage.meeting_preferences,
        summary_settings=summary_settings,
        caila_models=caila_models,
        summary_timezone=settings.default_timezone,
        grafana_url=None if settings.grafana_url is None else str(settings.grafana_url),
        grafana_auth_proxy=settings.grafana_auth_proxy,
        system_status=system_status,
    )
    host, port = settings.miniapp_host, settings.miniapp_port
    static = miniapp_static_path(settings.miniapp_static)

    async def serve() -> None:
        runner = web.AppRunner(api.app(static))
        await runner.setup()
        resources.append(runner.cleanup)
        await web.TCPSite(runner, host, port).start()

    return [serve]


def build_application(
    settings: Settings,
    *,
    registries: ApplicationRegistries | None = None,
    model: LanguageModel | None = None,
    caila_socket: str | None = None,
    local_docker: SnapshotReader | None = None,
) -> Application:
    factories = registries if registries is not None else default_registries()
    resources: Resources = []
    key = settings.caila_api_key
    if model is None and caila_socket is None and (key is None or not key.get_secret_value()):
        raise ValueError("ENVOY_CAILA_API_KEY is required")
    configure_logging()
    rng = factories.rngs.create("system")
    clock = factories.clocks.create("system")
    ids = factories.ids.create("uuid7")
    cipher = ContentCipher(rng)
    signing_key = SigningKey.from_bytes(bytes.fromhex(settings.agent_key.get_secret_value()))
    agent = AgentId(UUID(bytes=sha256(signing_key.public().to_bytes()).digest()[:16]))
    storage = factories.stores.create(
        settings.journal_store,
        settings=settings,
        cipher=cipher,
        ids=ids,
        resources=resources,
        clock=clock,
    )
    caila_models = None
    if model is None:
        caila_models = CailaModels(
            storage.caila_model,
            settings.caila_model,
            tuple(dict.fromkeys((settings.caila_model, *settings.caila_models))),
        )
        caila = CailaLanguageModel(
            key.get_secret_value() if caila_socket is None and key is not None else None,
            timeout=60 if caila_socket is None else 70,
            endpoint=settings.caila_endpoint,
            model=settings.caila_model,
            socket_path=caila_socket,
            select_model=caila_models.current,
            providers={name: profile.provider for name, profile in settings.caila_models.items()},
        )
        resources.append(caila.close)
        model = caila
    raw_sender = factories.senders.create(
        settings.telegram_transport, settings=settings, resources=resources, inbox=storage.inbox
    )
    source = factories.sources.create(settings.telegram_transport, sender=raw_sender)
    surface = factories.surfaces.create(settings.telegram_transport, sender=raw_sender)
    queue = OutboundQueue(
        raw_sender, settings.global_rate, settings.per_chat_rate, settings.max_retry_after, clock
    )
    sender = QueuedSender(queue, raw_sender)
    widgets = None
    if settings.owner_view == "widget":
        try:
            widget_transport = factories.widgets.create(
                settings.telegram_transport, sender=raw_sender
            )
        except UnknownImplementation:
            logger.info("owner_widgets_unavailable", transport=settings.telegram_transport)
        else:
            widgets = QueuedWidgetTransport(widget_transport, queue)

    def author(session: SessionId) -> JournalAuthor:
        return JournalAuthor(
            session,
            agent,
            signing_key,
            storage.committer,
            storage.store,
            storage.vault,
            cipher,
            clock,
        )

    stores = Stores(
        journal=SessionJournal(author, storage.store, storage.vault, cipher),
        mandates=storage.mandates,
        sessions=storage.sessions,
        connections=storage.connections,
        ledger=storage.ledger,
        scheduler=storage.scheduler,
        delivery=storage.delivery,
        usage=storage.usage,
        signing=storage.signing,
        owner_views=storage.owner_views,
        invitations=storage.invitations,
        mandate_cards=storage.mandate_cards,
        admin_invites=storage.admin_invites,
        meeting_bookings=storage.meeting_bookings,
        meeting_preferences=storage.meeting_preferences,
    )

    def owner_view(text: TextOwnerView) -> OwnerView:
        return factories.owner_views.create(
            "widget" if widgets is not None else "text",
            text=text,
            widgets=widgets,
            sessions=storage.sessions,
            store=storage.owner_views,
            clock=clock,
            settings=settings,
        )

    stars = cast(StarsApi, raw_sender) if hasattr(raw_sender, "send_invoice") else None
    wiring = _agent_wiring(settings, storage, signing_key, clock, stars)
    if wiring is not None:
        disputes = DisputeFlow(
            storage.disputes,
            AdminArbiter(sender, settings.arbiter_user_id),
            wiring.deposits,
            clock,
            rng,
            timeout=timedelta(days=settings.arbiter_timeout_days),
            sender=sender,
            answerer=cast(CallbackAnswerer, surface),
        )
        reputation = ReputationBook(
            storage.reputation,
            DecayingCounters(timedelta(days=settings.reputation_half_life_days)),
            clock,
        )
        wiring = replace(
            wiring,
            disputes=disputes,
            bot_username=getattr(raw_sender, "bot_username", None),
            reputation=reputation,
        )
    summary_settings = SummarySettings(
        storage.summary_settings, settings.summary_hour, settings.summary_enabled
    )
    redis_state = (
        None
        if settings.redis_url is None
        else RedisDialogState(settings.redis_url.get_secret_value(), str(agent))
    )
    if redis_state is not None:
        resources.append(redis_state.close)
    calendar = CalendarSync(storage.calendar_links, storage.mandates, clock)
    resources.append(calendar.close)
    pipeline = assemble_pipeline(
        PipelineConfig(
            owner_ids=settings.owner_ids,
            timezone=settings.default_timezone,
            agent_name=settings.agent_name,
            inbound_max_text_length=settings.inbound_max_text_length,
            inbound_rate_per_minute=settings.inbound_rate_per_minute,
            summary_hour=settings.summary_hour,
            summary_settings=summary_settings,
            admin_url=_miniapp_view_url(settings, "admin"),
            meetings_url=_miniapp_view_url(settings, "meetings"),
            editor_url=_miniapp_view_url(settings, "editor"),
            miniapp_url=settings.miniapp_url,
            subscriptions=storage.subscriptions,
            calendar_links=calendar,
            calendar_url=(
                f"{settings.miniapp_url}#calendar"
                if settings.miniapp_port is not None
                and settings.miniapp_url
                and settings.miniapp_url.startswith("https://")
                else None
            ),
        ),
        stores,
        sender,
        surface,
        model,
        signing_key,
        clock,
        rng,
        owner_view,
        widgets,
        wiring,
        dialog_state=redis_state,
        meeting_inputs=redis_state,
        connection_lookup=getattr(raw_sender, "get_business_connection", None),
    )
    if wiring is not None:
        pipeline.processor.disputes = wiring.disputes
    ticks: list[Callable[[datetime], Awaitable[None]]] = []
    startup: list[Callable[[], Awaitable[None]]] = [calendar.start]
    if wiring is not None and wiring.deposits is not None:
        ticks.append(_deposit_tick(wiring.deposits))
        provider = wiring.deposits.provider
        if isinstance(provider, StarsProvider) and stars is not None:
            pipeline.processor.payments = PaymentUpdates(wiring.deposits, provider, stars, sender)
    managed = _managed(
        settings, storage, pipeline, raw_sender, cipher, signing_key, rng, clock, ticks
    )
    if managed is not None:
        pipeline.processor.managed = managed
        startup.append(managed.resume)
        resources.append(managed.close)

    async def check_caila() -> bool:
        return await asyncio.to_thread(caila_ready)

    async def collect_metrics() -> None:
        await asyncio.gather(
            *(
                collect()
                for collect in (
                    storage.collect_metrics,
                    None if redis_state is None else redis_state.collect_metrics,
                )
                if collect is not None
            )
        )

    jobs = ScheduledJobs(stores.scheduler, pipeline.processor.run_job, clock)
    recovery = Recovery(stores.sessions, pipeline.processor, jobs)
    runtime = Runtime(
        source,
        pipeline.processor,
        jobs,
        recovery,
        clock,
        daily_summary=pipeline.daily_summary,
        agents=pipeline.agent_flow,
        startup=[
            *_miniapp(
                settings,
                storage,
                pipeline,
                signing_key,
                agent,
                clock,
                rng,
                resources,
                summary_settings,
                caila_models,
                calendar,
                SystemStatus(
                    telegram=raw_sender.ping if isinstance(raw_sender, AiogramAdapter) else None,
                    postgres=storage.check_database,
                    redis=None if redis_state is None else redis_state.ping,
                    containers=settings.docker_status_snapshot,
                    kubernetes=settings.kubernetes_status_snapshot,
                    caila=None if caila_socket is None else check_caila,
                    model=model if settings.incident_diagnostics else None,
                    local_docker=local_docker,
                ),
            ),
            *_telegram_startup(settings, pipeline, surface, raw_sender, signing_key),
            *startup,
        ],
        ticks=ticks,
        metrics=lambda: metrics_server(
            settings.metrics_host,
            settings.metrics_port,
            collect=collect_metrics,
        ),
    )

    async def close() -> None:
        await queue.close()
        for cleanup in reversed(resources):
            await cleanup()

    return Application(
        storage.store,
        storage.vault,
        cipher,
        signing_key.public(),
        JournalVerifier(),
        sender,
        source,
        pipeline,
        runtime,
        author,
        close,
    )
