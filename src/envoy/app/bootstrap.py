from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import cast
from uuid import UUID

from aiohttp import web
from anthropic import AsyncAnthropic

from envoy.app.agent_flow import AgentFlow
from envoy.app.application import Application
from envoy.app.deposit_flow import DepositFlow
from envoy.app.dispute_flow import AdminArbiter, DisputeFlow
from envoy.app.jobs import ScheduledJobs
from envoy.app.journal import SessionJournal
from envoy.app.managed_bot_flow import (
    ManagedBotFlow,
    ManagedBotRecord,
    UpdateHandler,
)
from envoy.app.miniapp import OwnerApi
from envoy.app.owner_view import OwnerView, TextOwnerView
from envoy.app.payment_updates import PaymentUpdates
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
from envoy.crypto.aead import ContentCipher
from envoy.crypto.keys import SigningKey
from envoy.domain.ids import AgentId, SessionId
from envoy.domain.telegram import BotMessageUpdate, ReplyMarkup, SentMessage, TextEntity, Update
from envoy.execution.reputation import DecayingCounters
from envoy.journal.chain import JournalAuthor
from envoy.journal.verifier import JournalVerifier
from envoy.llm.caila import CailaLanguageModel
from envoy.llm.claude import ClaudeLanguageModel
from envoy.llm.fake import ScriptedLanguageModel
from envoy.llm.ports import LanguageModel
from envoy.observability.logging import configure_logging
from envoy.payments.registry import compensators, payment_providers
from envoy.payments.stars import StarsProvider
from envoy.payments.stars_api import StarsApi
from envoy.ports.clock import Clock, FixedClock, SystemClock
from envoy.ports.ids import IdGenerator, SequentialIdGenerator, UuidV7Generator
from envoy.ports.registry import Registry
from envoy.ports.rng import Rng, SeededRng, SystemRng
from envoy.protocol.delegation import fingerprint_description
from envoy.protocol.limits import ProtocolLimits
from envoy.telegram.adapter import AiogramAdapter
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
from envoy.widgets.owner_view import WidgetOwnerView


@dataclass(frozen=True)
class ApplicationRegistries:
    stores: Registry[Storage]
    senders: Registry[MessageSender]
    sources: Registry[UpdateSource]
    surfaces: Registry[TelegramSurface]
    models: Registry[LanguageModel]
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
        chat_id: int,
        text: str,
        *,
        reply_markup: ReplyMarkup | None = None,
        business_connection_id: str | None = None,
        thread_id: int | None = None,
        entities: tuple[TextEntity, ...] = (),
    ) -> SentMessage:
        return await self._queue.submit(
            chat_id,
            text,
            reply_markup=reply_markup,
            business_connection_id=business_connection_id,
            thread_id=thread_id,
            entities=entities,
        )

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
                chat_id, message_id, text, reply_markup=reply_markup, entities=entities
            ),
        )


def _models_registry() -> Registry[LanguageModel]:
    models = Registry[LanguageModel]()
    models.register("fake", lambda **_: ScriptedLanguageModel())

    def anthropic(settings: Settings, resources: Resources) -> LanguageModel:
        if settings.anthropic_api_key is None:
            raise ValueError("ENVOY_ANTHROPIC_API_KEY is required")
        client = AsyncAnthropic(api_key=settings.anthropic_api_key.get_secret_value())
        resources.append(client.close)
        return ClaudeLanguageModel(client, settings.llm_model, timeout=60)

    models.register("anthropic", anthropic)

    def caila(settings: Settings, resources: Resources) -> LanguageModel:
        if settings.caila_api_key is None:
            raise ValueError("ENVOY_CAILA_API_KEY is required")
        client = CailaLanguageModel(settings.caila_api_key.get_secret_value(), timeout=60)
        resources.append(client.close)
        return client

    models.register("caila", caila)
    return models


def default_registries() -> ApplicationRegistries:
    senders = Registry[MessageSender]()
    senders.register("fake", lambda **_: FakeTransport())

    def aiogram(settings: Settings, resources: Resources) -> MessageSender:
        if settings.bot_token is None:
            raise ValueError("ENVOY_BOT_TOKEN is required")
        adapter = AiogramAdapter(settings.bot_token.get_secret_value(), settings.telegram_api_base)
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
        _models_registry(),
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
            raise ValueError("ENVOY_PAYMENT_PROVIDER=stars needs a Telegram transport with Stars")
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
        raise ValueError("Agent protocol needs ENVOY_AGENT_BOT_ID and ENVOY_AGENT_OWNER_ID")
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


def _startup(
    pipeline: Pipeline, surface: object, signing_key: SigningKey
) -> list[Callable[[], Awaitable[None]]]:
    setter = getattr(surface, "set_description", None)
    if pipeline.agent_flow is None or setter is None:
        return []
    text = fingerprint_description(signing_key.public())

    async def publish() -> None:
        await setter(text)

    return [publish]


def _managed(
    settings: Settings,
    storage: Storage,
    pipeline: Pipeline,
    raw_sender: MessageSender,
    cipher: ContentCipher,
    signing_key: SigningKey,
    rng: Rng,
    ticks: list[Callable[[datetime], Awaitable[None]]],
) -> ManagedBotFlow | None:
    factory = pipeline.agent_factory
    if factory is None or not hasattr(raw_sender, "request_managed_bot"):
        return None
    flows: dict[int, AgentFlow] = {}
    base = settings.telegram_api_base

    def clients(token: str, record: ManagedBotRecord) -> ManagedBotProfile:
        return AiogramAdapter(token, base)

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
    )


def _miniapp(
    settings: Settings,
    storage: Storage,
    pipeline: Pipeline,
    signing_key: SigningKey,
    agent: AgentId,
    clock: Clock,
    rng: Rng,
    resources: Resources,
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
        escalations=flow,
    )
    host, port = settings.miniapp_host, settings.miniapp_port
    bundled_static = Path(__file__).resolve().parents[1] / "_miniapp"
    if settings.miniapp_static is not None:
        static = Path(settings.miniapp_static)
    else:
        static = bundled_static if bundled_static.is_dir() else Path("miniapp/dist")

    async def serve() -> None:
        runner = web.AppRunner(api.app(static))
        await runner.setup()
        await web.TCPSite(runner, host, port).start()
        resources.append(runner.cleanup)

    return [serve]


def build_application(
    settings: Settings, *, registries: ApplicationRegistries | None = None
) -> Application:
    factories = registries if registries is not None else default_registries()
    resources: Resources = []
    configure_logging()
    rng = factories.rngs.create("system")
    clock = factories.clocks.create("system")
    ids = factories.ids.create("uuid7")
    cipher = ContentCipher(rng)
    signing_key = SigningKey.from_bytes(bytes.fromhex(settings.agent_key.get_secret_value()))
    agent = AgentId(UUID(bytes=sha256(signing_key.public().to_bytes()).digest()[:16]))
    storage = factories.stores.create(
        settings.journal_store, settings=settings, cipher=cipher, ids=ids, resources=resources
    )
    raw_sender = factories.senders.create(
        settings.telegram_transport, settings=settings, resources=resources
    )
    source = factories.sources.create(settings.telegram_transport, sender=raw_sender)
    surface = factories.surfaces.create(settings.telegram_transport, sender=raw_sender)
    model = factories.models.create(settings.llm, settings=settings, resources=resources)
    queue = OutboundQueue(
        raw_sender, settings.global_rate, settings.per_chat_rate, settings.max_retry_after, clock
    )
    sender = QueuedSender(queue, raw_sender)
    widgets = (
        QueuedWidgetTransport(
            factories.widgets.create(settings.telegram_transport, sender=raw_sender), queue
        )
        if settings.owner_view == "widget"
        else None
    )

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
        usage=storage.usage,
        owner_views=storage.owner_views,
        invitations=storage.invitations,
        mandate_cards=storage.mandate_cards,
    )

    def owner_view(text: TextOwnerView) -> OwnerView:
        return factories.owner_views.create(
            settings.owner_view,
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
    pipeline = assemble_pipeline(
        PipelineConfig(
            owner_ids=settings.owner_ids,
            timezone=settings.default_timezone,
            agent_name=settings.agent_name,
            inbound_max_text_length=settings.inbound_max_text_length,
            inbound_rate_per_minute=settings.inbound_rate_per_minute,
            llm_daily_token_budget=settings.llm_daily_token_budget,
            summary_hour=settings.summary_hour,
            miniapp_url=settings.miniapp_url,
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
    )
    if wiring is not None:
        pipeline.processor.disputes = wiring.disputes
    ticks: list[Callable[[datetime], Awaitable[None]]] = []
    startup: list[Callable[[], Awaitable[None]]] = []
    if wiring is not None and wiring.deposits is not None:
        ticks.append(_deposit_tick(wiring.deposits))
        provider = wiring.deposits.provider
        if isinstance(provider, StarsProvider) and stars is not None:
            pipeline.processor.payments = PaymentUpdates(wiring.deposits, provider, stars, sender)
    managed = _managed(settings, storage, pipeline, raw_sender, cipher, signing_key, rng, ticks)
    if managed is not None:
        pipeline.processor.managed = managed
        startup.append(managed.resume)
        resources.append(managed.close)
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
            *_startup(pipeline, surface, signing_key),
            *_miniapp(settings, storage, pipeline, signing_key, agent, clock, rng, resources),
            *startup,
        ],
        ticks=ticks,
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
