import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from uuid import UUID, uuid5

import structlog

from envoy.app.delivery import deliver
from envoy.app.escalation import Choice, EscalationResolver, parse_cause
from envoy.app.execution_flow import ExecutionFlow
from envoy.app.meeting_bookings import MeetingBookings, meeting_interval
from envoy.app.meeting_details import (
    meeting_starts,
    offer_minutes,
    suggested_meeting_title,
    with_meeting_duration,
    with_offer_duration,
)
from envoy.app.meeting_preferences import MeetingPreferenceStore
from envoy.app.owner_view import OwnerPresenter
from envoy.app.personal_calendar import (
    CalendarLinks,
    CalendarUnavailable,
    resolve_calendar_mandate,
    with_calendar,
)
from envoy.app.ports import BusinessConnectionRepository, Job, SessionRecord
from envoy.app.renderer import REPLY_PERMISSION, MessageRenderer
from envoy.app.steps import SessionContext, SessionSteps
from envoy.domain.events import (
    Closed,
    Decided,
    Delivered,
    Disclosed,
    Escalated,
    IntentParsed,
    MandateAttested,
    Outcome,
    OwnerResolved,
    Resolution,
    SessionOpened,
)
from envoy.domain.ids import MandateId, OfferHash, SessionId, owner_for_user
from envoy.domain.intent import (
    AcceptIntent,
    DeclineOffer,
    OffTopic,
    OutsideOptions,
    Propose,
    RejectIntent,
    Unclear,
)
from envoy.domain.meeting import meeting_title
from envoy.domain.offer import IssueValue, Offer
from envoy.domain.session import SessionState
from envoy.domain.telegram import BusinessConnection, BusinessMessageUpdate, CallbackUpdate
from envoy.engine.engine import Accept, Counter, NegotiationEngine, Reject
from envoy.execution.checklist import meeting_time
from envoy.llm.translator import (
    ConversationTurn,
    IssueDescriptor,
    NegotiationContext,
    TranslationFailed,
    Translator,
)
from envoy.llm.validation import validate_intent
from envoy.locale import tr
from envoy.mandate.compiler import CompiledMandate, compile_mandate
from envoy.mandate.schema import DatetimeIssue
from envoy.security.authorizer import Action, Allow, Deny, Escalate
from envoy.security.projection import ClarificationProjection, OfferProjection
from envoy.telegram.formatting import heading_entities, miniapp_markup
from envoy.telegram.links import topic_link
from envoy.telegram.ports import (
    BotIdentity,
    CallbackAnswerer,
    SendRejected,
    TopicCreator,
    TopicUnavailable,
)

logger = structlog.get_logger()
SESSION_NAMESPACE = UUID("2b0c8e4f-9a61-4d7e-8f35-6c1d0a9e7b52")
UNCLEAR_LIMIT = 3
CONTEXT_TURNS = 12
CONTEXT_TURN_CHARS = 512
COUNTEROFFER_LIMIT = 5
COUNTEROFFER_TIMEOUT = 2
CLOSING_REASONS = {"escalation_timeout", "session_deadline"}

type EngineFactory = Callable[[CompiledMandate], NegotiationEngine]


def _closed(ctx: SessionContext) -> bool:
    return ctx.view.state is SessionState.CLOSED


def session_id_for(connection_id: str, chat_id: int, cause: int) -> SessionId:
    return SessionId(uuid5(SESSION_NAMESPACE, f"{connection_id}:{chat_id}:{cause}"))


def _all_times_passed(compiled: CompiledMandate, now: datetime) -> bool:
    if compiled.template != "meeting":
        return False
    return any(
        isinstance(issue, DatetimeIssue)
        and all((end or start) <= now for start, end in issue.end_times().items())
        for issue in compiled.grid.issues
    )


class SessionFlow:
    def __init__(
        self,
        steps: SessionSteps,
        connections: BusinessConnectionRepository,
        execution: ExecutionFlow,
        translator: Translator,
        engines: EngineFactory,
        topics: TopicCreator,
        answerer: CallbackAnswerer,
        identity: BotIdentity,
        messages: MessageRenderer,
        presenter: OwnerPresenter,
        timezone: str,
        agent_name: str,
        *,
        calendar_links: CalendarLinks | None = None,
        meeting_bookings: MeetingBookings | None = None,
        miniapp_url: str | None = None,
        meeting_preferences: MeetingPreferenceStore | None = None,
    ) -> None:
        self._steps = steps
        self._connections = connections
        self._execution = execution
        self._translator = translator
        self._engines = engines
        self._topics = topics
        self._answerer = answerer
        self._identity = identity
        self._messages = messages
        self._presenter = presenter
        self.resolver = EscalationResolver(steps, self)
        self._timezone = timezone
        self._agent_name = agent_name
        self._calendar_links = calendar_links
        self._meeting_bookings = meeting_bookings
        self._miniapp_url = miniapp_url
        self._meeting_preferences = meeting_preferences

    async def open(
        self,
        connection: BusinessConnection,
        chat_id: int,
        cause: int,
        *,
        active_limit: int | None = None,
        title: str | None = None,
    ) -> SessionId | None:
        steps = self._steps
        if active_limit is not None and not connection.can_reply:
            text = tr("session.reply_permission", reply_permission=REPLY_PERMISSION)
            await steps.sender.send_message(
                connection.user_chat_id, text, entities=heading_entities(text)
            )
            return None
        owner = owner_for_user(connection.owner_user_id)
        identity = session_id_for(connection.id, chat_id, cause)
        calendar_mandate = None
        record = await steps.sessions.get(identity)
        if record is None:
            active = await steps.sessions.find_active(connection.id, chat_id)
            if active is not None:
                await steps.notify_owner(active, tr("session.already_negotiating"))
                return active.id
            stored = await steps.mandates.active(owner)
            if stored is None:
                if self._miniapp_url is None:
                    await steps.sender.send_message(
                        connection.user_chat_id,
                        tr("session.setup_text"),
                    )
                else:
                    text = tr("session.setup_miniapp")
                    await steps.sender.send_message(
                        connection.user_chat_id,
                        text,
                        reply_markup=miniapp_markup(self._miniapp_url),
                        entities=heading_entities(text, ("/envoy",)),
                    )
                return None
            if (
                active_limit is not None
                and await steps.sessions.count_active(owner) >= active_limit
            ):
                if active_limit == 0:
                    text = tr("session.tier_limit")
                else:
                    title = (
                        tr("session.one_active")
                        if active_limit == 1
                        else tr("session.active_limit", active_limit=active_limit)
                    )
                    text = tr("session.active_limit_hint", title=title)
                await steps.sender.send_message(
                    connection.user_chat_id, text, entities=heading_entities(text, ("/stop",))
                )
                return None
            compiled = steps.compile(stored)
            now = steps.clock.now()
            if stored.mandate.calendar_schedule is None and _all_times_passed(compiled, now):
                await steps.sender.send_message(
                    connection.user_chat_id, self._messages.owner_notice("meeting_time_passed")
                )
                return None
            try:
                mandate = await resolve_calendar_mandate(
                    self._calendar_links, owner, stored.mandate, now
                )
                if mandate is not stored.mandate:
                    compiled = compile_mandate(mandate)
                if compiled.template == "meeting" and any(
                    isinstance(issue, DatetimeIssue) and any(issue.ends) for issue in mandate.issues
                ):
                    # The duration is negotiated later; check whether any meeting can fit.
                    starts = await meeting_starts(
                        mandate, now, self._meeting_bookings, owner, identity
                    )
                    mandate = with_meeting_duration(mandate, 1, starts=starts)
                    compiled = compile_mandate(mandate)
                calendar_mandate = await with_calendar(
                    self._calendar_links if stored.mandate.calendar_schedule is None else None,
                    owner,
                    mandate,
                    compiled,
                    now=now,
                    bookings=self._meeting_bookings,
                    session=identity,
                    use_snapshot=True,
                )
            except CalendarUnavailable:
                await steps.sender.send_message(
                    connection.user_chat_id, self._messages.owner_notice("calendar_unavailable")
                )
                return None
            if not calendar_mandate.constraints.mask().any():
                await steps.sender.send_message(
                    connection.user_chat_id,
                    tr("session.no_options"),
                )
                return None
            try:
                topic = await self._topics.create_topic(
                    connection.user_chat_id, tr("session.topic", chat_id=chat_id)
                )
            except TopicUnavailable:
                topic = None
            record = SessionRecord(
                id=identity,
                owner_id=owner,
                mandate_id=stored.id,
                connection_id=connection.id,
                counterpart_chat_id=chat_id,
                owner_chat_id=connection.user_chat_id,
                topic_id=topic,
                deadline=steps.clock.now() + stored.mandate.limits.session_deadline,
            )
            await steps.sessions.create(record)
        ctx = await steps.load(record)
        if _closed(ctx):
            return record.id
        if calendar_mandate is not None:
            ctx.compiled = calendar_mandate
        elif not await self._refresh_calendar(ctx):
            return record.id
        if not ctx.has(SessionOpened):
            await steps.append(
                ctx,
                SessionOpened(
                    owner_id=record.owner_id,
                    mandate_id=record.mandate_id,
                    connection_id=record.connection_id,
                    counterpart_chat_id=record.counterpart_chat_id,
                    owner_chat_id=record.owner_chat_id,
                    topic_id=record.topic_id,
                    deadline=record.deadline,
                    title=title,
                ),
            )
            await steps.append(
                ctx,
                MandateAttested(mandate_id=MandateId(ctx.stored.id), version=ctx.stored.version),
            )
            await steps.scheduler.schedule(self._deadline_job(record))
            await self._announce(record)
        if not await self._disclose(ctx, cause):
            return record.id
        if ctx.view.round == 0 and ctx.view.last_decision is None:
            missing = ctx.compiled.grid.ids
            if ctx.compiled.template == "meeting":
                missing += ("duration",)
            await self._act(ctx, cause, Action("ask_clarification", missing=missing))
        for pending in list(ctx.view.undelivered):
            await self._deliver(ctx, pending)
        await self._presenter.refresh(ctx)
        return record.id

    async def _expire_meeting(self, ctx: SessionContext) -> None:
        await self._steps.close(ctx, Outcome.expired, "meeting_time_passed")
        await self._steps.notify_owner(
            ctx.record, self._messages.owner_notice("meeting_time_passed")
        )

    async def _refresh_calendar(
        self, ctx: SessionContext, duration_minutes: int | None = None, offer: Offer | None = None
    ) -> bool:
        now = self._steps.clock.now()
        mandate = ctx.stored.mandate
        if mandate.calendar_schedule is None and _all_times_passed(
            self._steps.compile(ctx.stored), now
        ):
            await self._expire_meeting(ctx)
            return False
        reference = (
            offer
            or (ctx.view.pending.offer if ctx.view.pending else None)
            or ctx.view.last_outgoing
            or ctx.view.last_incoming
        )
        minutes = (
            duration_minutes
            or (offer_minutes(reference) if reference else None)
            or ctx.view.duration_minutes
        )
        calendar_managed = mandate.calendar_schedule is not None
        if calendar_managed:
            active = await self._steps.mandates.active(ctx.record.owner_id)
            if active is None or active.id != ctx.stored.id:
                await self._steps.close(ctx, Outcome.expired, "mandate_changed")
                return False
        try:
            mandate = await resolve_calendar_mandate(
                self._calendar_links, ctx.record.owner_id, mandate, now
            )
        except CalendarUnavailable:
            await self._steps.notify_owner(
                ctx.record, self._messages.owner_notice("calendar_unavailable")
            )
            return False
        if mandate.template == "meeting" and minutes is not None:
            starts = await meeting_starts(
                mandate, now, self._meeting_bookings, ctx.record.owner_id, ctx.record.id
            )
            if reference is not None and isinstance(
                start := reference.values.get("time"), datetime
            ):
                starts = (*starts, start)
            mandate = with_meeting_duration(mandate, minutes, starts=starts)
        compiled = (
            self._steps.compile(ctx.stored)
            if mandate is ctx.stored.mandate
            else compile_mandate(mandate)
        )
        try:
            ctx.compiled = await with_calendar(
                None if calendar_managed else self._calendar_links,
                ctx.record.owner_id,
                mandate,
                compiled,
                now=now,
                bookings=self._meeting_bookings,
                session=ctx.record.id,
            )
        except CalendarUnavailable:
            await self._steps.notify_owner(
                ctx.record, self._messages.owner_notice("calendar_unavailable")
            )
            return False
        ctx.calendar_checked = True
        return True

    def _passed(self, offer: Offer | None) -> bool:
        when = meeting_time(offer) if offer is not None else None
        return when is not None and when <= self._steps.clock.now()

    async def present(self, record: SessionRecord) -> None:
        await self._presenter.refresh(await self._steps.load(record))

    async def close_disconnected(self, record: SessionRecord) -> None:
        ctx = await self._steps.load(record)
        await self._steps.close(ctx, Outcome.expired, "business_disconnected")
        await self._presenter.refresh(ctx)

    @staticmethod
    def _deadline_job(record: SessionRecord) -> Job:
        return Job(
            f"{record.id}:deadline",
            "session_deadline",
            record.id,
            record.deadline,
            {"phase": "negotiation"},
        )

    @staticmethod
    def _escalation_job(record: SessionRecord, cause: int, expires: datetime) -> Job:
        return Job(
            f"{record.id}:escalation:{cause}",
            "escalation_timeout",
            record.id,
            expires,
            {"cause": cause},
        )

    async def ensure_jobs(self, record: SessionRecord) -> None:
        ctx = await self._steps.load(record)
        state = ctx.view.state
        scheduler = self._steps.scheduler
        if state is SessionState.CLOSED:
            closed = next(event for event in reversed(ctx.events) if isinstance(event, Closed))
            await self._steps.close(ctx, closed.outcome, closed.reason)
            return
        if state in (SessionState.INIT, SessionState.NEGOTIATING, SessionState.PENDING_OWNER):
            if self._meeting_bookings is not None:
                await self._meeting_bookings.release(record.owner_id, record.id)
            if state is not SessionState.INIT:
                await scheduler.schedule(self._deadline_job(record))
        pending = ctx.view.pending
        if pending is not None and pending.expires_at is not None:
            await scheduler.schedule(
                self._escalation_job(record, pending.cause, pending.expires_at)
            )
        if state in (SessionState.AGREED, SessionState.EXECUTING):
            await self._steps.sessions.mark_agreed(record.id, self._steps.clock.now())
            if ctx.view.undelivered and record.shared_with is None:
                await self._execution.confirm(ctx)
            else:
                await self._execution.schedule(ctx)

    async def _announce(self, record: SessionRecord) -> None:
        text = tr("session.started")
        if record.topic_id is not None:
            link = topic_link(await self._identity.bot_username(), record.topic_id)
            text = tr("session.progress_link", text=text, link=link)
        await self._steps.sender.send_message(
            record.owner_chat_id, text, entities=heading_entities(text)
        )

    async def _disclose(self, ctx: SessionContext, cause: int) -> bool:
        if ctx.view.disclosed:
            return True
        record = ctx.record
        if await self._steps.window_open(record):
            owner_name = tr("session.generic_owner")
            try:
                await self._steps.sender.send_message(
                    record.counterpart_chat_id,
                    self._messages.disclosure(owner_name, self._agent_name),
                    business_connection_id=record.connection_id,
                )
            except SendRejected:
                pass
            else:
                await self._steps.append(ctx, Disclosed())
                return True
        if ctx.find(Escalated, cause) is None:
            await self._steps.append(ctx, Escalated(cause=cause, reason="reply_window_closed"))
            await self._steps.notify_owner(
                record, self._messages.owner_notice("reply_window_closed")
            )
        return False

    async def _act(
        self,
        ctx: SessionContext,
        cause: int,
        action: Action,
        approved: frozenset[OfferHash] = frozenset(),
    ) -> None:
        steps = self._steps
        decided = ctx.find(Decided, cause)
        if decided is None:
            if self._passed(action.offer):
                await self._expire_meeting(ctx)
                return
            verdict = await steps.authorize(ctx, action, approved)
            if (
                action.kind == "accept_offer"
                and action.offer is not None
                and self._meeting_bookings is not None
                and isinstance(verdict, (Allow, Escalate))
                and (isinstance(verdict, Allow) or verdict.reason == "reply_window_closed")
                and (interval := meeting_interval(action.offer)) is not None
                and not await self._meeting_bookings.reserve(
                    ctx.record.owner_id, ctx.record.id, interval
                )
            ):
                verdict = Deny("calendar_conflict")
            match verdict:
                case Allow() | Escalate(reason="reply_window_closed"):
                    kind = "allow"
                case Escalate():
                    kind = "escalate"
                case Deny():
                    kind = "deny"
            decided = Decided(
                cause=cause,
                kind=action.kind,
                offer=action.offer,
                verdict=kind,
                reason=verdict.reason if isinstance(verdict, Deny) else action.reason,
                missing=action.missing,
            )
            await steps.append(ctx, decided)
            logger.info(
                "negotiation_action_authorized",
                session_id=str(ctx.record.id),
                step=decided.kind,
                outcome=decided.verdict,
                reason=verdict.reason if isinstance(verdict, Deny | Escalate) else decided.reason,
            )
            if isinstance(verdict, Deny):
                logger.info("authorizer_denied", sid=str(ctx.record.id), reason=verdict.reason)
                await steps.notify_owner(ctx.record, self._messages.owner_notice(verdict.reason))
        if decided.verdict == "escalate":
            await self._escalate(ctx, decided)
        elif decided.verdict == "allow":
            if decided.kind == "accept_offer":
                await steps.sessions.mark_agreed(ctx.record.id, steps.clock.now())
                await self._execution.confirm(ctx)
            await self._deliver(ctx, decided)

    async def _escalate(self, ctx: SessionContext, decided: Decided) -> None:
        if ctx.find(Escalated, decided.cause) is not None:
            return
        expires = self._steps.clock.now() + ctx.compiled.escalation.timeout
        if decided.offer is not None and (when := meeting_time(decided.offer)) is not None:
            expires = min(expires, when)
        await self._steps.append(
            ctx, Escalated(cause=decided.cause, reason="confirm_action", expires_at=expires)
        )
        await self._steps.scheduler.schedule(
            self._escalation_job(ctx.record, decided.cause, expires)
        )

    def _text(self, ctx: SessionContext, decided: Decided) -> str:
        match decided.kind:
            case "send_offer" | "accept_offer" if decided.offer is not None:
                offer = Offer(
                    values={
                        issue: value
                        for issue, value in OfferProjection().project(decided.offer).items()
                        if isinstance(value, (str, int)) and not isinstance(value, bool)
                    }
                )
                if decided.kind == "send_offer":
                    return self._messages.offer(offer, reason=decided.reason)
                return self._execution.counterpart_card(decided.offer, ctx.view.title)
            case "ask_clarification":
                missing = ClarificationProjection().project(decided.missing)["missing"]
                parsed = ctx.find(IntentParsed, decided.cause)
                partial_time = (
                    parsed.intent.partial.get("time")
                    if parsed is not None and isinstance(parsed.intent, Unclear)
                    else None
                )
                return self._messages.clarification(
                    [str(item) for item in missing] if isinstance(missing, list) else [],
                    partial_time=partial_time,
                )
            case _:
                return self._messages.rejection(decided.reason)

    async def _deliver(
        self, ctx: SessionContext, decided: Decided, *, during_reply: int | None = None
    ) -> None:
        if decided not in ctx.view.undelivered or ctx.view.state is SessionState.CLOSED:
            return
        record = ctx.record
        if not await self._steps.window_open(record):
            logger.info(
                "negotiation_delivery",
                session_id=str(record.id),
                step=decided.kind,
                outcome="parked",
                reason="reply_window_closed",
            )
            await self._park(ctx, decided.cause)
            return
        if self._passed(decided.offer):
            await self._expire_meeting(ctx)
            return
        text = self._text(ctx, decided)
        entities = heading_entities(text) if decided.kind in ("send_offer", "accept_offer") else ()
        markup = (
            await self._execution.counterpart_markup(record, self._identity)
            if decided.kind == "accept_offer"
            else None
        )

        async def send() -> int:
            message = await self._steps.sender.send_message(
                record.counterpart_chat_id,
                text,
                business_connection_id=record.connection_id,
                reply_markup=markup,
                entities=entities,
            )
            return message.message_id

        result = await deliver(
            self._steps.delivery,
            f"{record.id}:counterpart:{decided.cause}",
            send,
            retry_rejected=True,
        )
        logger.info(
            "negotiation_delivery",
            session_id=str(record.id),
            step=decided.kind,
            outcome=result.state,
            message_id=result.message_id or None,
        )
        if result.state == "rejected":
            await self._park(ctx, decided.cause)
            return
        await self._steps.append(
            ctx,
            Delivered(
                cause=decided.cause,
                message_id=result.message_id,
                during_reply=during_reply,
                conversation_text=(
                    text
                    if result.state == "sent"
                    and decided.kind in ("send_offer", "ask_clarification")
                    else None
                ),
            ),
        )
        await self._after_delivery(ctx, decided)

    async def _park(self, ctx: SessionContext, cause: int) -> None:
        if ctx.find(Escalated, cause) is None:
            await self._steps.append(ctx, Escalated(cause=cause, reason="reply_window_closed"))
            await self._steps.notify_owner(
                ctx.record, self._messages.owner_notice("reply_window_closed")
            )

    async def _after_delivery(self, ctx: SessionContext, decided: Decided) -> None:
        if decided.kind == "reject_session" and ctx.view.state is not SessionState.CLOSED:
            outcome = Outcome.expired if decided.reason in CLOSING_REASONS else Outcome.rejected
            await self._steps.close(ctx, outcome, decided.reason or "rejected")
            await self._steps.notify_owner(ctx.record, tr("session.negotiation_failed"))

    async def flush_undelivered(self, record: SessionRecord) -> None:
        ctx = await self._steps.load(record)
        await self._flush_undelivered(ctx)

    async def _flush_undelivered(
        self, ctx: SessionContext, *, during_reply: int | None = None
    ) -> None:
        record = ctx.record
        if ctx.view.state in (SessionState.INIT, SessionState.CLOSED):
            return
        await self.recover_resolution(ctx)
        if _closed(ctx):
            return
        if (
            ctx.stored.mandate.calendar_schedule is None
            and ctx.view.state is SessionState.NEGOTIATING
            and _all_times_passed(ctx.compiled, self._steps.clock.now())
        ):
            await self._expire_meeting(ctx)
            return
        agreed = ctx.view.state in (SessionState.AGREED, SessionState.EXECUTING)
        if not agreed and not ctx.view.disclosed and not await self._disclose(ctx, 0):
            return
        pending = list(ctx.view.undelivered)
        if any(self._passed(decided.offer) for decided in pending):
            await self._expire_meeting(ctx)
            return
        if not agreed and any(decided.offer is not None for decided in pending):
            if not await self._refresh_calendar(ctx):
                return
            if ctx.compiled is not self._steps.compile(ctx.stored) and any(
                decided.offer is not None
                and not ctx.compiled.constraints.is_feasible(decided.offer)
                for decided in pending
            ):
                await self._steps.close(ctx, Outcome.rejected, "calendar_conflict")
                await self._steps.notify_owner(
                    record, self._messages.owner_notice("calendar_conflict")
                )
                return
        for decided in pending:
            await self._deliver(ctx, decided, during_reply=during_reply)

    async def recover_resolution(self, ctx: SessionContext) -> None:
        for event in reversed(ctx.events):
            if isinstance(event, Decided):
                return
            if isinstance(event, OwnerResolved):
                await self.proceed(ctx, event.cause, -event.cause)
                return

    async def on_counterpart(self, record: SessionRecord, update: BusinessMessageUpdate) -> None:
        with structlog.contextvars.bound_contextvars(session_id=str(record.id)):
            logger.info("negotiation_message_processing")
            await self._on_counterpart(record, update)
            await self.present(record)

    def _negotiation_context(self, ctx: SessionContext, cause: int) -> NegotiationContext:
        history: deque[ConversationTurn] = deque(maxlen=CONTEXT_TURNS)
        decisions: dict[int, Decided] = {}
        active_offer = None
        last_question = None
        expects_duration = False
        expects_end = False
        for event in ctx.events:
            match event:
                case Delivered() if event.during_reply == cause:
                    break
                case IntentParsed() if event.cause == cause:
                    break
                case IntentParsed(conversation_text=str() as text):
                    history.append({"speaker": "counterpart", "text": text[:CONTEXT_TURN_CHARS]})
                case Decided(verdict="allow", kind="send_offer" | "ask_clarification"):
                    decisions[event.cause] = event
                case Delivered() if (decision := decisions.get(event.cause)) is not None:
                    text = event.conversation_text or self._text(ctx, decision)
                    history.append({"speaker": "envoy", "text": text[:CONTEXT_TURN_CHARS]})
                    active_offer = decision.offer
                    last_question = text if decision.kind == "ask_clarification" else None
                    expects_duration = last_question is not None and set(decision.missing) == {
                        "duration"
                    }
                    expects_end = last_question is not None and set(decision.missing) == {"end"}
        return NegotiationContext(
            tuple(history), last_question, active_offer, expects_duration, expects_end
        )

    async def _record_reply(self, ctx: SessionContext, parsed: IntentParsed) -> None:
        pending = ctx.view.pending
        await self._steps.append(ctx, parsed)
        if pending is not None and pending.expires_at is not None and ctx.view.pending is None:
            job = self._escalation_job(ctx.record, pending.cause, pending.expires_at)
            await self._steps.scheduler.cancel(job.key)

    async def _on_counterpart(self, record: SessionRecord, update: BusinessMessageUpdate) -> None:
        ctx = await self._steps.load(record)
        if ctx.view.state in (SessionState.AGREED, SessionState.EXECUTING, SessionState.CLOSED):
            return
        cause = update.update_id
        conversation = self._negotiation_context(ctx, cause)
        await self._flush_undelivered(ctx, during_reply=cause)
        pending = ctx.view.pending
        if not ctx.view.disclosed or ctx.view.state not in (
            SessionState.NEGOTIATING,
            SessionState.PENDING_OWNER,
        ):
            return
        if pending is not None:
            if (
                ctx.find(IntentParsed, cause) is not None
                or pending.cause == cause
                or ctx.compiled.template != "meeting"
            ):
                return
            # Only terms already supplied by the counterpart may be referenced.
            if pending.kind == "accept_offer":
                conversation = replace(
                    conversation,
                    active_offer=pending.offer,
                    last_question=None,
                    expects_end=False,
                    expects_duration=False,
                )
        if ctx.stored.mandate.calendar_schedule is None and _all_times_passed(
            ctx.compiled, self._steps.clock.now()
        ):
            await self._expire_meeting(ctx)
            return
        parsed = ctx.find(IntentParsed, cause)
        title = None
        if parsed is None:
            if ctx.find(Escalated, cause) is not None:
                return
            descriptors = [
                IssueDescriptor(issue.id, issue.kind) for issue in ctx.compiled.grid.issues
            ]
            if ctx.compiled.template == "meeting" and "time" in ctx.compiled.grid.ids:
                descriptors.append(IssueDescriptor("end", "datetime"))
            try:
                logger.info("user_message_received", message=update.text)
                reply = await self._translator.translate_reply(
                    update.text or "",
                    descriptors,
                    self._steps.clock.now(),
                    self._timezone,
                    previous=ctx.view.partial,
                    context=conversation,
                )
            except TranslationFailed:
                if pending is not None:
                    # An unreadable reply may have withdrawn the proposal.
                    await self._record_reply(
                        ctx,
                        IntentParsed(cause=cause, intent=Unclear(missing=ctx.compiled.grid.ids)),
                    )
                await self._steps.append(ctx, Escalated(cause=cause, reason="translator_failed"))
                await self._steps.notify_owner(
                    record, self._messages.owner_notice("translator_failed")
                )
                return
            intent = reply.intent
            minutes = reply.duration_minutes
            title = reply.title
            if ctx.compiled.template == "meeting" and isinstance(intent, Propose):
                interval_minutes = offer_minutes(intent.offer)
                minutes = interval_minutes or minutes
                duration = minutes or ctx.view.duration_minutes
                if "end" in intent.offer.values and interval_minutes is None:
                    partial = intent.offer.model_dump(mode="json")["values"]
                    del partial["end"]
                    intent = Unclear(missing=("end",), partial=partial)
                    minutes = None
                elif duration is None:
                    time = intent.offer.values.get("time")
                    end = next(
                        (
                            issue.end_times().get(time)
                            for issue in ctx.stored.mandate.issues
                            if issue.id == "time"
                            and isinstance(issue, DatetimeIssue)
                            and isinstance(time, datetime)
                            and ctx.stored.mandate.calendar_schedule is None
                        ),
                        None,
                    )
                    if end is not None:
                        intent = Propose(offer=Offer(values={**intent.offer.values, "end": end}))
                    else:
                        intent = Unclear(
                            missing=("duration",),
                            partial=intent.offer.model_dump(mode="json")["values"],
                        )
                else:
                    intent = Propose(offer=with_offer_duration(intent.offer, duration))
        else:
            intent = parsed.intent
            minutes = None
            if isinstance(intent, DeclineOffer) and parsed.declined_offer is not None:
                reference = parsed.declined_offer
                conversation = replace(
                    conversation, active_offer=reference if reference.values else None
                )
        if pending is not None:
            if isinstance(intent, (AcceptIntent, OffTopic)):
                return
            if isinstance(intent, Propose) and intent.offer == pending.offer:
                return
        calendar_ready = True
        if (
            isinstance(intent, (Propose, OutsideOptions))
            or conversation.active_offer is not None
            and isinstance(intent, (AcceptIntent, DeclineOffer))
        ) and not await self._refresh_calendar(
            ctx,
            minutes,
            (
                intent.offer
                if isinstance(intent, (Propose, OutsideOptions))
                else conversation.active_offer
            ),
        ):
            if pending is None or _closed(ctx):
                return
            # A calendar outage must not keep approval of outdated terms alive.
            calendar_ready = False
        if parsed is None:
            candidate = (
                intent.offer
                if isinstance(intent, Propose)
                else (conversation.active_offer if isinstance(intent, AcceptIntent) else None)
            )
            if (
                calendar_ready
                and title is None
                and ctx.view.title is None
                and ctx.compiled.template == "meeting"
                and candidate is not None
                and ctx.compiled.constraints.is_feasible(candidate)
                and ctx.compiled.utility.value(candidate) >= ctx.compiled.reservation
                and self._meeting_preferences is not None
                and (await self._meeting_preferences.get(ctx.record.owner_id)).get(
                    "auto_meeting_title"
                )
            ):
                title = suggested_meeting_title(candidate)
            parsed = IntentParsed(
                cause=cause,
                intent=validate_intent(intent, ctx.compiled.grid),
                title=title if ctx.compiled.template == "meeting" else None,
                duration_minutes=minutes if ctx.compiled.template == "meeting" else None,
                declined_offer=(
                    conversation.active_offer or Offer(values={})
                    if isinstance(intent, DeclineOffer)
                    else None
                ),
                conversation_text=(
                    (update.text or "")[:CONTEXT_TURN_CHARS]
                    if not isinstance(intent, OffTopic)
                    else None
                ),
            )
            await self._record_reply(ctx, parsed)
        if not calendar_ready:
            return
        logger.info("negotiation_intent_validated", intent=type(parsed.intent).__name__)
        decided = ctx.find(Decided, cause)
        action = (
            Action(decided.kind)
            if decided is not None
            else await self._action_for(ctx, cause, parsed, conversation)
        )
        logger.info("negotiation_action_selected", action=action.kind if action else None)
        if action is not None:
            await self._act(ctx, cause, action)

    async def _action_for(
        self, ctx: SessionContext, cause: int, parsed: IntentParsed, context: NegotiationContext
    ) -> Action | None:
        view = ctx.view
        active_offer = context.active_offer
        if (
            ctx.compiled.template == "meeting"
            and set(ctx.compiled.grid.ids) == {"time", "place"}
            and (
                isinstance(parsed.intent, (Propose, OutsideOptions))
                or isinstance(parsed.intent, (AcceptIntent, DeclineOffer))
                and active_offer is not None
            )
        ):
            declined = {}
            match parsed.intent:
                case AcceptIntent():
                    requested = active_offer
                case Propose() | OutsideOptions():
                    requested = parsed.intent.offer
                case DeclineOffer(issues=issues) if active_offer is not None:
                    requested = None
                    declined = {
                        issue: active_offer.values[issue]
                        for issue in issues
                        if issue in ctx.compiled.grid.ids and issue in active_offer.values
                    }
                case _:
                    requested = None
            return await self._meeting_action(
                ctx, requested, context, parsed.conversation_text, declined
            )
        match parsed.intent:
            case Propose(offer=offer):
                decision = self._engines(ctx.compiled).decide(
                    offer,
                    view.history,
                    view.round,
                    exclude=view.own_history,
                    own_history=view.own_history,
                )
                match decision:
                    case Accept():
                        return Action("accept_offer", decision.offer)
                    case Counter():
                        return Action("send_offer", decision.offer)
                    case _:
                        return Action("reject_session", reason=decision.reason)
            case OffTopic() if view.last_decision is None:
                return Action("ask_clarification", missing=ctx.compiled.grid.ids)
            case OffTopic():
                return None
            case AcceptIntent() | DeclineOffer() if active_offer is None:
                return Action("ask_clarification", missing=ctx.compiled.grid.ids)
            case AcceptIntent() | DeclineOffer() | OutsideOptions():
                if (
                    isinstance(parsed.intent, AcceptIntent)
                    and active_offer is not None
                    and ctx.compiled.constraints.is_feasible(active_offer)
                ):
                    return Action("accept_offer", active_offer)
                replacement = self._engines(ctx.compiled).decide(
                    None,
                    view.history,
                    view.round,
                    exclude=view.own_history,
                    own_history=view.own_history,
                )
                if isinstance(replacement, Counter):
                    return Action("send_offer", replacement.offer)
                return Action(
                    "reject_session",
                    reason=(
                        replacement.reason
                        if isinstance(replacement, Reject)
                        else "no_feasible_offer"
                    ),
                )
            case RejectIntent():
                return Action("reject_session", reason="counterpart_rejected")
            case Unclear(missing=missing):
                if view.clarifications >= UNCLEAR_LIMIT:
                    if ctx.find(Escalated, cause) is None and ctx.find(Decided, cause) is None:
                        await self._steps.append(
                            ctx, Escalated(cause=cause, reason="counterpart_unclear")
                        )
                        await self._steps.notify_owner(
                            ctx.record, self._messages.owner_notice("counterpart_unclear")
                        )
                    return None
                return Action("ask_clarification", missing=missing or ctx.compiled.grid.ids)

    @staticmethod
    def _refused_meeting_terms(ctx: SessionContext) -> tuple[tuple[str, IssueValue], ...]:
        """Recover explicit refusals from delivered offers and subsequent replies."""
        rejected: set[tuple[str, IssueValue]] = set()
        decisions: dict[int, Decided] = {}
        before_delivery: dict[int, Offer | None] = {}
        active = None
        for event in ctx.events:
            match event:
                case Decided(verdict="allow", kind="send_offer" | "ask_clarification"):
                    decisions[event.cause] = event
                case Delivered() if (decision := decisions.get(event.cause)) is not None:
                    if event.during_reply is not None:
                        before_delivery.setdefault(event.during_reply, active)
                    active = decision.offer
                case IntentParsed(intent=DeclineOffer(issues=issues), declined_offer=reference):
                    refused_offer = reference if reference is not None else active
                    if refused_offer is not None:
                        rejected.update(
                            (issue, refused_offer.values[issue])
                            for issue in issues
                            if issue in ctx.compiled.grid.ids and issue in refused_offer.values
                        )
                case IntentParsed(intent=Propose(offer=offer) | OutsideOptions(offer=offer)) if (
                    offer is not None
                ):
                    rejected.difference_update(offer.values.items())
                case IntentParsed(intent=AcceptIntent()):
                    accepted = before_delivery.get(event.cause, active)
                    if accepted is not None:
                        rejected.difference_update(accepted.values.items())
        return tuple(sorted(rejected, key=lambda item: (item[0], str(item[1]))))

    async def _meeting_action(
        self,
        ctx: SessionContext,
        requested: Offer | None,
        context: NegotiationContext,
        latest_reply: str | None,
        declined: dict[str, IssueValue],
    ) -> Action:
        compiled = ctx.compiled
        if (
            requested is not None
            and ctx.view.duration_minutes is not None
            and "end" not in requested.values
        ):
            requested = with_offer_duration(requested, ctx.view.duration_minutes)
        if (
            requested is not None
            and compiled.constraints.is_feasible(requested)
            and compiled.utility.value(requested) >= compiled.reservation
        ):
            return Action("accept_offer", requested)
        if ctx.view.round >= compiled.limits.max_rounds:
            return Action("reject_session", reason="round_limit")
        preferred = requested
        if declined and context.active_offer is not None:
            ignored = declined.keys() | ({"end"} if "time" in declined else set())
            preferred = Offer(
                values={
                    issue: value
                    for issue, value in context.active_offer.values.items()
                    if issue not in ignored
                }
            )
        options = self._engines(compiled).meeting_alternatives(
            preferred,
            ctx.view.own_history,
            COUNTEROFFER_LIMIT,
            declined,
            history=ctx.view.history,
            refused=self._refused_meeting_terms(ctx),
        )
        if not options:
            return Action("reject_session", reason="no_feasible_offer")
        alternative = options[0]
        if len(options) > 1:
            scores = [compiled.utility.value(offer) for offer in options]
            ranks = {score: rank for rank, score in enumerate(sorted(set(scores), reverse=True), 1)}
            try:
                async with asyncio.timeout(COUNTEROFFER_TIMEOUT):
                    chosen = await self._translator.choose_counteroffer(
                        options,
                        [ranks[score] for score in scores],
                        context,
                        latest_reply,
                        self._timezone,
                    )
                    if chosen in options:
                        alternative = chosen
            except TimeoutError, TranslationFailed:
                logger.info("counteroffer_selection_failed")
        reason = None
        if requested is not None:
            time_changed = any(
                alternative.values.get(key) != requested.values.get(key) for key in ("time", "end")
            )
            place_changed = alternative.values["place"] != requested.values["place"]
            if time_changed and place_changed:
                reason = "counter_time_and_place"
            elif time_changed:
                reason = "counter_time"
            elif place_changed:
                reason = "counter_place"
        return Action("send_offer", alternative, reason=reason)

    async def on_owner_command(
        self, update: BusinessMessageUpdate, *, active_limit: int | None = None
    ) -> None:
        command = (update.text or "").strip().split(maxsplit=1)
        name = command[0].lower() if command else ""
        if name == "/envoy":
            connection = await self._connections.get(update.connection_id)
            if connection is None:
                connection = BusinessConnection(
                    update.connection_id, update.user_id, update.user_id
                )
            await self.open(
                connection,
                update.chat_id,
                update.update_id,
                active_limit=active_limit,
                title=meeting_title(command[1]) if len(command) == 2 else None,
            )
        elif name == "/stop":
            record = await self._steps.sessions.find_active(update.connection_id, update.chat_id)
            if record is not None:
                ctx = await self._steps.load(record)
                if ctx.view.state in (SessionState.AGREED, SessionState.EXECUTING):
                    await self._execution.cancel(record)
                    ctx = await self._steps.load(record)
                else:
                    await self._steps.close(ctx, Outcome.rejected, "owner_stopped")
                    await self._steps.notify_owner(record, tr("session.stopped"))
                await self._presenter.refresh(ctx)

    async def _find_pending(self, user_id: int, cause: int) -> SessionContext | None:
        for record in await self._steps.sessions.list_active(owner_for_user(user_id)):
            ctx = await self._steps.load(record)
            if ctx.view.pending is not None and ctx.view.pending.cause == cause:
                return ctx
        return None

    async def record_resolution(self, ctx: SessionContext, resolution: Resolution) -> int | None:
        pending = ctx.view.pending
        if pending is None:
            return None
        if resolution == "approved":
            if not await self._refresh_calendar(ctx):
                return None
            decided = ctx.find(Decided, pending.cause)
            if (
                ctx.compiled is not self._steps.compile(ctx.stored)
                and decided is not None
                and decided.offer is not None
                and not ctx.compiled.constraints.is_feasible(decided.offer)
            ):
                await self._steps.notify_owner(
                    ctx.record, self._messages.owner_notice("calendar_conflict")
                )
                return None
        await self._steps.append(ctx, OwnerResolved(cause=pending.cause, resolution=resolution))
        return pending.cause

    async def proceed(self, ctx: SessionContext, cause: int, trigger: int) -> None:
        resolved = ctx.find(OwnerResolved, cause)
        if resolved is None or ctx.view.state is SessionState.CLOSED:
            return
        decided = ctx.find(Decided, cause)
        if resolved.resolution == "approved" and decided is not None:
            if not ctx.calendar_checked and not await self._refresh_calendar(ctx):
                return
            approved = frozenset() if decided.offer is None else frozenset({decided.offer.hash()})
            await self._act(ctx, trigger, Action(decided.kind, decided.offer), approved)
            return
        reason = "escalation_timeout" if resolved.resolution == "timeout" else "owner_declined"
        await self._act(ctx, trigger, Action("reject_session", reason=reason))
        if not _closed(ctx):
            outcome = Outcome.expired if resolved.resolution == "timeout" else Outcome.rejected
            await self._steps.close(ctx, outcome, reason)

    async def resolve(self, ctx: SessionContext, resolution: Resolution, trigger: int) -> None:
        cause = await self.record_resolution(ctx, resolution)
        if cause is not None:
            await self.proceed(ctx, cause, trigger)

    @staticmethod
    def callback_command(data: str) -> tuple[Choice, int] | None:
        action, _, raw = data.partition(":")
        cause = parse_cause(raw)
        if cause is None:
            return None
        if action == "approve":
            return "approve", cause
        if action == "decline":
            return "decline", cause
        return None

    async def callback_session(self, update: CallbackUpdate) -> SessionRecord | None:
        command = self.callback_command(update.data)
        if command is None:
            return None
        ctx = await self._find_pending(update.user_id, command[1])
        return None if ctx is None else ctx.record

    async def on_callback(self, update: CallbackUpdate) -> None:
        command = self.callback_command(update.data)
        if command is None:
            await self._answerer.answer_callback(update.callback_id, tr("common.unknown_command"))
            return
        choice, cause = command
        ctx = await self._find_pending(update.user_id, cause)
        if ctx is None:
            await self._answerer.answer_callback(update.callback_id, tr("common.decision_stale"))
            return
        result = await self.resolver.resolve(
            ctx.record.id, update.user_id, cause, choice, trigger=update.update_id
        )
        match result:
            case "recorded":
                text = tr("common.approved") if choice == "approve" else tr("common.declined")
            case "expired":
                text = tr("common.decision_expired")
            case "calendar_unavailable":
                text = tr("session.calendar_confirmation_failed")
            case _:
                text = tr("common.decision_stale")
        await self._answerer.answer_callback(update.callback_id, text)

    async def on_job(self, job: Job) -> None:
        if job.kind == "commitment_reminder" and job not in await self._steps.scheduler.pending(
            job.session
        ):
            return
        record = await self._steps.sessions.get(job.session)
        if record is None:
            await self._steps.scheduler.complete(job.key)
            return
        ctx = await self._steps.load(record)
        match job.kind:
            case "escalation_timeout":
                cause = job.payload.get("cause")
                pending = ctx.view.pending
                if isinstance(cause, int) and pending is not None and pending.cause == cause:
                    await self.resolve(ctx, "timeout", -cause)
                    await self._steps.notify_owner(record, tr("session.confirmation_timeout"))
            case "session_deadline":
                if job.payload.get("phase") == "execution":
                    await self._execution.on_deadline(ctx)
                elif ctx.view.state in (SessionState.NEGOTIATING, SessionState.PENDING_OWNER):
                    await self._steps.close(ctx, Outcome.expired, "session_deadline")
                    await self._steps.notify_owner(record, tr("session.expired"))
            case "meeting_notice":
                await self._execution.on_confirmation(ctx, job)
            case "commitment_reminder":
                await self._execution.on_reminder(
                    ctx, owner_only=job.payload.get("owner_only") is True
                )
        await self._steps.scheduler.complete(job.key)
        await self._presenter.refresh(ctx)
