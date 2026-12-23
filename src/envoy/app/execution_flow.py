import json
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog

from envoy.app.delivery import deliver
from envoy.app.meeting_details import offer_minutes
from envoy.app.owner_view import owner_decision_explanation
from envoy.app.ports import BusinessConnectionRepository, Job, SessionRecord
from envoy.app.renderer import MessageRenderer
from envoy.app.steps import SessionContext, SessionSteps
from envoy.domain.events import Closed, CommitmentDone, Outcome, PartyRole
from envoy.domain.ids import OwnerId, SessionId
from envoy.domain.offer import Offer
from envoy.domain.session import SessionState, fold
from envoy.domain.telegram import BusinessMessageUpdate, InlineButton, ReplyMarkup
from envoy.execution.checklist import Commitment, is_complete, meeting_time, plan_commitments
from envoy.locale import tr
from envoy.telegram.outbound import RetryAfter, TransientSendError
from envoy.telegram.ports import BotIdentity, MessageEditor, SendRejected, WidgetTransport
from envoy.widgets.resources import load_widget

logger = structlog.get_logger()
REMINDER_LEAD = timedelta(hours=1)
SHORT_LEAD = timedelta(minutes=15)
EXECUTION_GRACE = timedelta(hours=24)
MEETING_CARD_PREFIX = "meeting_"


class ExecutionFlow:
    def __init__(
        self,
        steps: SessionSteps,
        connections: BusinessConnectionRepository,
        renderer: MessageRenderer,
        timezone: str,
        meetings_url: str | None = None,
        widgets: WidgetTransport | None = None,
    ) -> None:
        self._steps = steps
        self._connections = connections
        self._renderer = renderer
        self._zone = ZoneInfo(timezone)
        self._meetings_url = meetings_url
        self._widgets = widgets

    def counterpart_card(
        self, offer: Offer, title: str | None, *, heading: str | None = None
    ) -> str:
        public = Offer(
            values={
                key: offer.values[key] for key in ("time", "end", "place") if key in offer.values
            }
        )
        text = self._renderer.accept(public)
        if heading is not None:
            _, _, terms = text.partition("\n\n")
            text = f"{heading}\n\n{terms}"
        if title:
            text = tr("meeting.details_with_title", text=text, title=title)
        if (minutes := offer_minutes(public)) is not None:
            text = tr("meeting.details_with_duration", text=text, minutes=minutes)
        return tr("meeting.details_with_timezone", text=text, key=self._zone.key)

    def meeting_moment(self, value: datetime) -> str:
        return value.astimezone(self._zone).strftime("%d.%m.%Y %H:%M")

    async def counterpart_markup(
        self, record: SessionRecord, identity: BotIdentity
    ) -> ReplyMarkup | None:
        if self._widgets is None:
            return None
        try:
            username = (await identity.bot_username()).removeprefix("@")
        except SendRejected, RetryAfter, TransientSendError:
            return None
        url = f"https://t.me/{username}?start={MEETING_CARD_PREFIX}{record.id.hex}"
        return ReplyMarkup(((InlineButton(tr("meeting.open"), url=url, style="primary"),),))

    async def open_counterpart_card(self, user_id: int, code: str) -> None:
        try:
            session = SessionId(UUID(hex=code))
        except ValueError:
            session = None
        record = None if session is None else await self._steps.sessions.get(session)
        text = tr("meeting.unavailable")
        if (
            record is not None
            and record.counterpart_chat_id == user_id
            and record.agreed_at is not None
            and record.shared_with is None
        ):
            view = fold(await self._steps.journal.events(record.id))
            if (
                view.agreed is not None
                and not view.undelivered
                and view.outcome in (None, Outcome.agreed, Outcome.fulfilled)
            ):
                text = self.counterpart_card(view.agreed, view.title)
                heading, _, body = text.partition("\n\n")
                state = json.dumps({"r": 1, "title": heading, "details": body}, ensure_ascii=False)
                if self._widgets is not None and len(state.encode("utf-8")) <= 1024:
                    try:
                        await self._widgets.send_widget(
                            user_id,
                            load_widget("meeting"),
                            state,
                            text,
                            thread_id=None,
                            allow_queries=False,
                        )
                    except SendRejected:
                        logger.warning("counterpart_widget_rejected", sid=str(record.id))
                    else:
                        return
        await self._steps.sender.send_message(user_id, text)

    async def notify_meeting(
        self,
        record: SessionRecord,
        text: str,
        *,
        title: str | None = None,
        explanation: str | None = None,
        reminder: bool = False,
        message_id: int | None = None,
        delivery_key: str | None = None,
    ) -> None:
        if title:
            text = tr("meeting.details_with_title", text=text, title=title)
        details = tr(
            "meeting.details_with_chat",
            text=text,
            key=self._zone.key,
            counterpart_chat_id=record.counterpart_chat_id,
        )
        if explanation:
            details += "\n\n" + tr("renderer.explanation_block", explanation=explanation)
        buttons: list[tuple[InlineButton, ...]] = []
        username = await self._counterpart_username(record)
        if username:
            buttons.append((InlineButton(f"@{username}", url=f"https://t.me/{username}"),))
        if self._meetings_url is not None:
            buttons.append((InlineButton(tr("meeting.list"), web_app_url=self._meetings_url),))
        buttons.append(
            (InlineButton(tr("meeting.cancel"), f"meeting:cancel:{record.id.hex}", "danger"),)
        )
        markup = ReplyMarkup(tuple(buttons), rich=not reminder, allow_fallback=reminder)
        sender = self._steps.sender
        if message_id is not None and isinstance(sender, MessageEditor):
            editor = sender
            target_id = message_id

            async def edit() -> int:
                await editor.edit_message(
                    record.owner_chat_id, target_id, details, reply_markup=markup
                )
                return target_id

            if delivery_key is not None:
                result = await deliver(
                    self._steps.delivery, f"{delivery_key}:edit", edit, edit=True
                )
                if result.state != "rejected":
                    return
            else:
                try:
                    await edit()
                    return
                except SendRejected:
                    logger.warning("meeting_card_edit_failed", sid=str(record.id))

        if delivery_key is None:
            await self._steps.notify_owner(record, details, markup, main_chat=True)
            return

        async def send() -> int:
            return (
                await sender.send_message(record.owner_chat_id, details, reply_markup=markup)
            ).message_id

        await deliver(self._steps.delivery, delivery_key, send)

    async def confirm(self, ctx: SessionContext, message_id: int | None = None) -> None:
        await self.schedule(ctx)
        if ctx.view.agreed is None:
            return
        scheduler = self._steps.scheduler
        job = Job(
            f"{ctx.record.id}:confirmation",
            "meeting_notice",
            ctx.record.id,
            self._steps.clock.now(),
            {"message_id": message_id},
        )
        await scheduler.schedule(job)
        current = next(
            (item for item in await scheduler.pending(ctx.record.id) if item.key == job.key),
            None,
        )
        if current is None or current.attempts:
            return
        try:
            await self.on_confirmation(ctx, current)
        except RetryAfter, TransientSendError:
            # The scheduled job owns further attempts.
            return
        await scheduler.complete(job.key)

    async def on_confirmation(self, ctx: SessionContext, job: Job) -> None:
        if ctx.view.agreed is None or ctx.view.state not in (
            SessionState.AGREED,
            SessionState.EXECUTING,
        ):
            return
        message_id = job.payload.get("message_id")
        await self.notify_meeting(
            ctx.record,
            self._renderer.deal_summary(ctx.view.agreed),
            title=ctx.view.title,
            explanation=owner_decision_explanation(ctx, ctx.view.last_decision),
            message_id=message_id if isinstance(message_id, int) else None,
            delivery_key=f"{ctx.record.id}:owner-confirmation",
        )

    async def _counterpart_username(self, record: SessionRecord) -> str | None:
        return await self._connections.chat_username(
            record.connection_id, record.counterpart_chat_id
        )

    async def cancel(self, record: SessionRecord) -> bool:
        steps = self._steps
        current = await steps.sessions.get(record.id)
        if current is None or current.closed_at is not None or current.agreed_at is None:
            return False
        ctx = await steps.load(current)
        last = ctx.events[-1] if ctx.events else None
        interrupted = isinstance(last, Closed) and last.reason == "owner_stopped"
        if not interrupted and ctx.view.state not in (
            SessionState.AGREED,
            SessionState.EXECUTING,
        ):
            return False
        peer = None
        if record.shared_with is not None:
            peer = await steps.sessions.get(record.shared_with)
            if peer is not None and peer.closed_at is None:
                if peer.agreed_at is None:
                    return False
                await steps.close(await steps.load(peer), Outcome.rejected, "owner_stopped")
        await steps.close(ctx, Outcome.rejected, "owner_stopped")

        title = f" «{ctx.view.title}»" if ctx.view.title else ""
        text = tr("meeting.cancelled", title=title)
        if not ctx.view.undelivered:
            await self._notify_cancellation(record, peer, text)
        try:
            await steps.notify_owner(record, text, main_chat=True)
        except RetryAfter, TransientSendError:
            logger.warning("owner_cancellation_not_delivered", sid=str(record.id))
        return True

    async def _notify_cancellation(
        self, record: SessionRecord, peer: SessionRecord | None, text: str
    ) -> None:
        steps = self._steps
        chat = record.counterpart_chat_id if peer is None else peer.owner_chat_id
        try:
            await steps.sender.send_message(chat, text)
            return
        except SendRejected, RetryAfter, TransientSendError:
            pass
        if await steps.window_open(record):
            try:
                await steps.sender.send_message(
                    record.counterpart_chat_id,
                    text,
                    business_connection_id=record.connection_id,
                )
                return
            except SendRejected, RetryAfter, TransientSendError:
                pass
        logger.warning("meeting_cancellation_not_delivered", sid=str(record.id))

    async def _reminder(self, session: SessionId, now: datetime) -> Job | None:
        return next(
            (
                job
                for job in await self._steps.scheduler.pending(session, include_paused=True)
                if job.kind == "commitment_reminder" and job.run_at > now
            ),
            None,
        )

    async def set_reminder(
        self, record: SessionRecord, enabled: bool
    ) -> dict[str, str | None] | None:
        current = await self._steps.sessions.get(record.id)
        if current is None or current.closed_at is not None:
            return None
        job = await self._reminder(record.id, self._steps.clock.now())
        if job is None:
            return None
        await self._steps.scheduler.set_paused(job.key, not enabled)
        return {"reminder": job.run_at.isoformat() if enabled else None}

    async def upcoming(self, owner: OwnerId) -> list[dict[str, object]]:
        now = self._steps.clock.now()
        meetings: list[tuple[datetime, dict[str, object]]] = []
        for record in await self._steps.sessions.list_active(owner):
            if record.agreed_at is None:
                continue
            view = fold(await self._steps.journal.events(record.id))
            if view.state not in (SessionState.AGREED, SessionState.EXECUTING):
                continue
            offer = view.agreed
            if offer is None:
                continue
            start = meeting_time(offer)
            end = offer.values.get("end")
            finish = end if isinstance(end, datetime) else None
            if start is None or (finish or start) <= now:
                continue
            profile = await self._connections.chat_profile(
                record.connection_id, record.counterpart_chat_id
            )
            reminder = await self._reminder(record.id, now)
            meetings.append(
                (
                    start,
                    {
                        "id": str(record.id),
                        "start": start.isoformat(),
                        "end": finish.isoformat() if finish else None,
                        "place": offer.values.get("place"),
                        **({"title": view.title} if view.title else {}),
                        "chat_id": record.counterpart_chat_id,
                        **({"username": profile.username} if profile.username else {}),
                        **({"first_name": profile.first_name} if profile.first_name else {}),
                        "reminder": (
                            reminder.run_at.isoformat()
                            if reminder is not None and not reminder.paused
                            else None
                        ),
                        "reminder_available": reminder is not None,
                    },
                )
            )
        return [item for _, item in sorted(meetings, key=lambda pair: pair[0])]

    def plan(self, ctx: SessionContext) -> tuple[Commitment, ...]:
        offer = ctx.view.agreed
        if offer is None:
            return ()
        time = meeting_time(offer)
        local = (
            offer
            if time is None
            else offer.model_copy(
                update={"values": {**offer.values, "time": time.astimezone(self._zone)}}
            )
        )
        return plan_commitments(local, "meeting")

    async def schedule(self, ctx: SessionContext) -> None:
        offer = ctx.view.agreed
        time = None if offer is None else meeting_time(offer)
        now = self._steps.clock.now()
        if time is None:
            return
        record = ctx.record
        lead = REMINDER_LEAD if time - REMINDER_LEAD > now else SHORT_LEAD
        if time - lead > now:
            await self._steps.scheduler.schedule(
                Job(
                    f"{record.id}:reminder",
                    "commitment_reminder",
                    record.id,
                    time - lead,
                    {"owner_only": lead == SHORT_LEAD},
                )
            )
        end = offer.values.get("end") if offer is not None else None
        finish = end if isinstance(end, datetime) else time
        deadline = finish + EXECUTION_GRACE if ctx.view.state is SessionState.EXECUTING else finish
        await self._steps.scheduler.schedule(
            Job(
                f"{record.id}:execution_deadline",
                "session_deadline",
                record.id,
                deadline,
                {"phase": "execution"},
            )
        )

    async def on_tasks_done(self, record: SessionRecord, update: BusinessMessageUpdate) -> None:
        ctx = await self._steps.load(record)
        if ctx.view.state is not SessionState.EXECUTING:
            return
        party: PartyRole = "owner" if update.user_id == record.owner_chat_id else "counterpart"
        size = len(ctx.view.checklist)
        for task_id in update.done_task_ids:
            index = task_id - 1
            if 0 <= index < size and (party, index) not in ctx.view.commitments_done:
                await self._steps.append(ctx, CommitmentDone(party=party, index=index))
        if is_complete(ctx.view, self.plan(ctx)):
            await self._steps.close(ctx, Outcome.fulfilled, "all_commitments_done")
            await self._steps.notify_owner(record, tr("meeting.fulfilled"))

    async def on_deadline(self, ctx: SessionContext) -> None:
        if ctx.view.state is SessionState.AGREED:
            if ctx.view.undelivered:
                await self._steps.close(ctx, Outcome.expired, "meeting_time_passed")
            else:
                await self._steps.close(ctx, Outcome.agreed, "meeting_started")
        elif ctx.view.state is SessionState.EXECUTING:
            await self._steps.close(ctx, Outcome.expired, "execution_deadline")
            await self._steps.notify_owner(ctx.record, tr("meeting.expired"))

    async def on_reminder(self, ctx: SessionContext, *, owner_only: bool = False) -> None:
        if ctx.view.state not in (SessionState.AGREED, SessionState.EXECUTING):
            return
        if ctx.view.agreed is None:
            return
        when = meeting_time(ctx.view.agreed)
        if when is None or when <= self._steps.clock.now():
            return
        text = self._renderer.reminder(ctx.view.agreed)
        await self.notify_meeting(
            ctx.record,
            text,
            title=ctx.view.title,
            reminder=True,
            delivery_key=f"{ctx.record.id}:owner-reminder",
        )
        if (
            not owner_only
            and not ctx.view.undelivered
            and ctx.record.shared_with is None
            and await self._steps.window_open(ctx.record)
        ):

            async def send() -> int:
                message = await self._steps.sender.send_message(
                    ctx.record.counterpart_chat_id,
                    (
                        tr("meeting.details_with_title", text=text, title=ctx.view.title)
                        if ctx.view.title
                        else text
                    ),
                    business_connection_id=ctx.record.connection_id,
                )
                return message.message_id

            await deliver(self._steps.delivery, f"{ctx.record.id}:counterpart-reminder", send)
