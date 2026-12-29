from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol, cast

from envoy.app.admin_invites import AdminInvites, InMemoryAdminInvites
from envoy.app.agent_flow import AgentFlow
from envoy.app.agent_ports import DelegationSource, ProtocolRepository
from envoy.app.daily_summary import SUMMARY_HOUR, DailySummary
from envoy.app.delivery import DeliveryStore, MemoryDeliveryStore
from envoy.app.deposit_flow import DepositFlow
from envoy.app.dialogs import DialogMachine, DialogState, MemoryDialogState
from envoy.app.dispute_flow import DisputeFlow
from envoy.app.execution_flow import ExecutionFlow
from envoy.app.invitations import (
    InMemoryInvitationRepository,
    InvitationFlow,
    InvitationRepository,
)
from envoy.app.journal import SessionJournal
from envoy.app.locks import SessionLocks
from envoy.app.mandate_widget import (
    InMemoryMandateCardStore,
    MandateCardStore,
    MandateWidgetFlow,
)
from envoy.app.meeting_bookings import InMemoryMeetingBookings, MeetingBookings
from envoy.app.meeting_input import MeetingInputStore, MemoryMeetingInputStore
from envoy.app.meeting_preferences import InMemoryMeetingPreferences, MeetingPreferenceStore
from envoy.app.memory import InMemoryOwnerViewStore
from envoy.app.owner_flow import OwnerFlow
from envoy.app.owner_signing import OwnerSigningStore
from envoy.app.owner_view import OwnerPresenter, OwnerView, TextOwnerView
from envoy.app.personal_calendar import CalendarLinks
from envoy.app.personal_plan import FreePersonalPlans, PersonalAccess, PersonalPlans, Subscriptions
from envoy.app.ports import (
    BusinessConnectionRepository,
    OwnerViewStore,
    Scheduler,
    SessionRepository,
    UpdateLedger,
)
from envoy.app.processor import ConfiguredOwnerDirectory, ConnectionLookup, UpdateProcessor
from envoy.app.psi_flow import PrivacyNegotiation
from envoy.app.renderer import TemplateRenderer
from envoy.app.reputation import ReputationBook
from envoy.app.session_flow import SessionFlow
from envoy.app.shared_meeting import SharedMeetingFlow
from envoy.app.steps import SessionSteps
from envoy.app.summary_settings import SummarySettings
from envoy.app.widget_queries import WidgetQueryFlow
from envoy.app.window import ReplyWindow
from envoy.crypto.keys import SigningKey
from envoy.engine.engine import NegotiationEngine
from envoy.engine.opponent import opponent_from_spec
from envoy.engine.strategy import strategy_from_spec
from envoy.llm.budget import UsageTrackingLanguageModel
from envoy.llm.ports import LanguageModel, UsageLedger
from envoy.llm.translator import LlmTranslator
from envoy.mandate.compiler import CompiledMandate
from envoy.mandate.ports import MandateStore
from envoy.ports.clock import Clock
from envoy.ports.rng import Rng
from envoy.privacy.dh_psi import set_intersections
from envoy.protocol.delegation import KeyRegistry
from envoy.protocol.limits import ProtocolLimits
from envoy.security.authorizer import Authorizer
from envoy.security.inbound import InboundFilter
from envoy.security.rules import (
    ConstraintsRule,
    DepositRequiredRule,
    DepositRequiresOwner,
    DepositWithinLimit,
    EscalationRule,
    LimitsRule,
    ProviderMatchesGoods,
    ReplyWindowRule,
    SessionStateRule,
)
from envoy.telegram.ports import (
    BotIdentity,
    CallbackAnswerer,
    InviteSurface,
    MessageSender,
    TopicCreator,
    WidgetTransport,
)


class TelegramSurface(TopicCreator, CallbackAnswerer, BotIdentity, Protocol):
    pass


@dataclass(frozen=True)
class PipelineConfig:
    owner_ids: frozenset[int]
    timezone: str
    agent_name: str = "Envoy"
    inbound_max_text_length: int = 2000
    inbound_rate_per_minute: int = 20
    summary_hour: int = SUMMARY_HOUR
    miniapp_url: str | None = None
    personal_plans: PersonalPlans = field(default_factory=FreePersonalPlans)
    subscriptions: Subscriptions | None = None
    calendar_links: CalendarLinks | None = None
    calendar_url: str | None = None
    admin_url: str | None = None
    meetings_url: str | None = None
    summary_settings: SummarySettings | None = None
    editor_url: str | None = None


@dataclass(frozen=True)
class Stores:
    journal: SessionJournal
    mandates: MandateStore
    sessions: SessionRepository
    connections: BusinessConnectionRepository
    ledger: UpdateLedger
    scheduler: Scheduler
    usage: UsageLedger
    signing: OwnerSigningStore
    delivery: DeliveryStore = field(default_factory=MemoryDeliveryStore)
    owner_views: OwnerViewStore = field(default_factory=InMemoryOwnerViewStore)
    invitations: InvitationRepository = field(default_factory=InMemoryInvitationRepository)
    mandate_cards: MandateCardStore = field(default_factory=InMemoryMandateCardStore)
    admin_invites: AdminInvites = field(default_factory=InMemoryAdminInvites)
    meeting_bookings: MeetingBookings = field(default_factory=InMemoryMeetingBookings)
    meeting_preferences: MeetingPreferenceStore = field(default_factory=InMemoryMeetingPreferences)


type OwnerViewFactory = Callable[[TextOwnerView], OwnerView]


@dataclass(frozen=True)
class AgentWiring:
    repo: ProtocolRepository
    registry: KeyRegistry
    delegations: DelegationSource
    agent_key: SigningKey
    bot_id: int
    owner_user_id: int
    limits: ProtocolLimits = field(default_factory=ProtocolLimits)
    deposits: DepositFlow | None = None
    payment_provider: str = "disabled"
    disputes: DisputeFlow | None = None
    bot_username: Callable[[], Awaitable[str | None]] | None = None
    reputation: ReputationBook | None = None


@dataclass(frozen=True)
class Pipeline:
    processor: UpdateProcessor
    session_flow: SessionFlow
    owner_flow: OwnerFlow
    execution: ExecutionFlow
    steps: SessionSteps
    stores: Stores
    window: ReplyWindow
    authorizer: Authorizer
    owner_view: OwnerView
    text_view: TextOwnerView
    presenter: OwnerPresenter
    widget_queries: WidgetQueryFlow | None
    daily_summary: DailySummary
    agent_flow: AgentFlow | None = None
    agent_factory: Callable[[int, int, MessageSender], AgentFlow] | None = None
    invitations: InvitationFlow | None = None
    mandate_widget: MandateWidgetFlow | None = None


def default_authorizer() -> Authorizer:
    return Authorizer(
        [
            SessionStateRule(),
            ConstraintsRule(),
            LimitsRule(),
            EscalationRule(),
            DepositRequiredRule(),
            DepositWithinLimit(),
            ProviderMatchesGoods(),
            DepositRequiresOwner(),
            ReplyWindowRule(),
        ]
    )


def default_engine(compiled: CompiledMandate) -> NegotiationEngine:
    return NegotiationEngine(
        compiled,
        strategy_from_spec(compiled.strategy),
        opponent_from_spec(compiled.opponent, compiled.limits.max_rounds),
    )


def assemble_pipeline(
    config: PipelineConfig,
    stores: Stores,
    sender: MessageSender,
    surface: TelegramSurface,
    model: LanguageModel,
    signing_key: SigningKey,
    clock: Clock,
    rng: Rng,
    owner_views: OwnerViewFactory | None = None,
    widgets: WidgetTransport | None = None,
    agent: AgentWiring | None = None,
    dialog_state: DialogState | None = None,
    connection_lookup: ConnectionLookup | None = None,
    meeting_inputs: MeetingInputStore | None = None,
) -> Pipeline:
    miniapp_url = config.miniapp_url
    if miniapp_url is not None and not miniapp_url.startswith("https://"):
        miniapp_url = None
    renderer = TemplateRenderer(config.timezone)
    window = ReplyWindow(stores.connections, clock)
    authorizer = default_authorizer()
    translator = LlmTranslator(UsageTrackingLanguageModel(model, stores.usage, clock))
    steps = SessionSteps(
        stores.journal,
        stores.sessions,
        stores.mandates,
        stores.scheduler,
        sender,
        clock,
        authorizer,
        window,
        meeting_bookings=stores.meeting_bookings,
        delivery=stores.delivery,
    )
    execution = ExecutionFlow(
        steps, stores.connections, renderer, config.timezone, config.meetings_url, widgets
    )
    text_view = TextOwnerView(sender, renderer, stores.owner_views)
    owner_view: OwnerView = text_view if owner_views is None else owner_views(text_view)
    presenter = OwnerPresenter(owner_view, renderer)
    session_flow = SessionFlow(
        steps,
        stores.connections,
        execution,
        translator,
        default_engine,
        surface,
        surface,
        surface,
        renderer,
        presenter,
        config.timezone,
        config.agent_name,
        calendar_links=config.calendar_links,
        meeting_preferences=stores.meeting_preferences,
        meeting_bookings=stores.meeting_bookings,
        miniapp_url=miniapp_url,
    )
    owner_flow = OwnerFlow(
        translator,
        stores.mandates,
        sender,
        surface,
        stores.journal,
        signing_key,
        renderer,
        clock,
        config.timezone,
        rng,
        owner_signing=stores.signing,
        miniapp_url=miniapp_url,
    )
    access = (
        None
        if config.subscriptions is None
        else PersonalAccess(config.subscriptions, config.owner_ids, clock, stores.admin_invites)
    )
    inbound = InboundFilter(
        ConfiguredOwnerDirectory(config.owner_ids, stores.connections, access, connection_lookup),
        config.inbound_max_text_length,
        config.inbound_rate_per_minute,
    )
    daily_summary = DailySummary(
        steps,
        owner_view,
        stores.owner_views,
        surface,
        surface,
        config.timezone,
        config.summary_hour,
        access=access,
        connections=stores.connections,
        settings=config.summary_settings,
    )
    locks = SessionLocks()
    dialogs = DialogMachine(dialog_state if dialog_state is not None else MemoryDialogState())
    mandate_widget = MandateWidgetFlow(
        widgets,
        stores.mandate_cards,
        stores.mandates,
        sender,
        rng,
        lambda value: renderer.value(value.isoformat()),
        config.miniapp_url,
    )
    widget_queries = (
        None
        if widgets is None
        else WidgetQueryFlow(
            widgets,
            stores.sessions,
            stores.owner_views,
            session_flow.resolver,
            dialogs,
            clock,
            text_view,
            mandate_widget,
        )
    )
    invitations = InvitationFlow(
        stores.invitations,
        sender,
        surface,
        cast(InviteSurface, surface) if hasattr(surface, "answer_guest") else None,
        clock,
        rng,
    )

    def agent_factory(bot_id: int, owner_user: int, channel: MessageSender) -> AgentFlow:
        assert agent is not None
        flow = AgentFlow(
            agent.repo,
            agent.registry,
            agent.delegations,
            stores.mandates,
            stores.journal,
            channel,
            authorizer,
            default_engine,
            clock,
            rng,
            agent.agent_key,
            bot_id,
            owner_user,
            human_sessions=stores.sessions,
            answerer=surface,
            invitations=invitations,
            limits=agent.limits,
            privacy=PrivacyNegotiation(set_intersections.create("dh_ristretto255"), rng),
            deposits=agent.deposits,
            payment_provider=agent.payment_provider,
            disputes=agent.disputes,
            bot_username=getattr(channel, "bot_username", agent.bot_username),
            reputation=agent.reputation,
            calendar_links=config.calendar_links,
            meeting_bookings=stores.meeting_bookings,
            choose_meeting_offer=translator.choose_agent_offer,
            renderer=renderer,
        )
        if agent.disputes is not None:
            agent.disputes.subscribe(bot_id, flow.on_verdict)
        if agent.deposits is not None:
            agent.deposits.subscribe(bot_id, flow.on_deposit)
        return flow

    agent_flow = None if agent is None else agent_factory(agent.bot_id, agent.owner_user_id, sender)
    processor = UpdateProcessor(
        stores.ledger,
        inbound,
        session_flow,
        owner_flow,
        execution,
        stores.connections,
        stores.sessions,
        window,
        locks,
        widget_queries,
        agent_flow,
        invitations,
        mandate_widget,
        personal_plans=config.personal_plans,
        calendar_url=config.calendar_url,
        admin_url=config.admin_url,
        access=access,
        dialogs=dialogs,
        shared_meetings=SharedMeetingFlow(
            steps,
            stores.connections,
            session_flow,
            execution,
            renderer,
            stores.meeting_bookings,
            config.personal_plans,
            access,
            config.calendar_links,
            stores.meeting_preferences,
            translator,
            surface,
            meeting_inputs if meeting_inputs is not None else MemoryMeetingInputStore(),
            config.editor_url,
        ),
    )
    return Pipeline(
        processor,
        session_flow,
        owner_flow,
        execution,
        steps,
        stores,
        window,
        authorizer,
        owner_view,
        text_view,
        presenter,
        widget_queries,
        daily_summary,
        agent_flow=agent_flow,
        agent_factory=None if agent is None else agent_factory,
        invitations=invitations,
        mandate_widget=mandate_widget,
    )
