from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import structlog

from envoy.app.ports import Job, SessionRecord
from envoy.app.renderer import MessageRenderer
from envoy.app.steps import SessionContext, SessionSteps
from envoy.domain.events import CommitmentDone, Outcome, PartyRole
from envoy.domain.ids import OwnerId
from envoy.domain.session import SessionState, fold
from envoy.domain.telegram import BusinessMessageUpdate, InlineButton, ReplyMarkup
from envoy.execution.checklist import Commitment, is_complete, meeting_time, plan_commitments
from envoy.telegram.ports import SendRejected

logger = structlog.get_logger()
REMINDER_LEAD = timedelta(hours=1)
SHORT_LEAD = timedelta(minutes=15)
EXECUTION_GRACE = timedelta(hours=24)


class ExecutionFlow:
    def __init__(
        self,
        steps: SessionSteps,
        renderer: MessageRenderer,
        timezone: str,
        meetings_url: str | None = None,
    ) -> None:
        self._steps = steps
        self._renderer = renderer
        self._zone = ZoneInfo(timezone)
        self._meetings_markup = (
            ReplyMarkup(((InlineButton("Мои встречи", web_app_url=meetings_url),),))
            if meetings_url
            else None
        )

    async def notify_meeting(
        self, record: SessionRecord, text: str, *, title: str | None = None
    ) -> None:
        if title:
            text = f"{text}\nНазвание — {title}"
        details = f"{text}\nЧасовой пояс — {self._zone.key}\nЧат — {record.counterpart_chat_id}"
        await self._steps.notify_owner(record, details, self._meetings_markup, main_chat=True)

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
            if offer is None or view.undelivered:
                continue
            start = meeting_time(offer)
            end = offer.values.get("end")
            finish = end if isinstance(end, datetime) else None
            if start is None or (finish or start) <= now:
                continue
            pending = await self._steps.scheduler.pending(record.id)
            reminder = next(
                (
                    job.run_at
                    for job in pending
                    if job.kind == "commitment_reminder" and job.run_at > now
                ),
                None,
            )
            meetings.append(
                (
                    start,
                    {
                        "start": start.isoformat(),
                        "end": finish.isoformat() if finish else None,
                        "place": offer.values.get("place"),
                        **({"title": view.title} if view.title else {}),
                        "chat_id": record.counterpart_chat_id,
                        "reminder": reminder.isoformat() if reminder else None,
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
        # Older sessions with a Telegram checklist still allow participants to mark tasks.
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
            await self._steps.notify_owner(record, "Встреча состоялась. Все пункты отмечены.")

    async def on_deadline(self, ctx: SessionContext) -> None:
        if ctx.view.state is SessionState.AGREED:
            await self._steps.close(ctx, Outcome.agreed, "meeting_started")
        elif ctx.view.state is SessionState.EXECUTING:
            await self._steps.close(ctx, Outcome.expired, "execution_deadline")
            await self._steps.notify_owner(
                ctx.record, "Срок встречи истёк. В списке остались открытые пункты."
            )

    async def on_reminder(self, ctx: SessionContext, *, owner_only: bool = False) -> None:
        if ctx.view.state not in (SessionState.AGREED, SessionState.EXECUTING):
            return
        if ctx.view.agreed is None or ctx.view.undelivered:
            return
        when = meeting_time(ctx.view.agreed)
        if when is None or when <= self._steps.clock.now():
            return
        text = self._renderer.reminder(ctx.view.agreed)
        await self.notify_meeting(ctx.record, text, title=ctx.view.title)
        if (
            not owner_only
            and ctx.record.shared_with is None
            and await self._steps.window_open(ctx.record)
        ):
            try:
                await self._steps.sender.send_message(
                    ctx.record.counterpart_chat_id,
                    f"{text}\nНазвание — {ctx.view.title}" if ctx.view.title else text,
                    business_connection_id=ctx.record.connection_id,
                )
            except SendRejected:
                logger.warning("reminder_not_delivered", sid=str(ctx.record.id))
