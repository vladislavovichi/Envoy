from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import structlog

from envoy.app.ports import Job, SessionRecord
from envoy.app.renderer import MessageRenderer
from envoy.app.steps import SessionContext, SessionSteps
from envoy.domain.events import CommitmentDone, Outcome, PartyRole
from envoy.domain.session import SessionState
from envoy.domain.telegram import BusinessMessageUpdate
from envoy.execution.checklist import Commitment, is_complete, meeting_time, plan_commitments
from envoy.telegram.ports import SendRejected

logger = structlog.get_logger()
REMINDER_LEAD = timedelta(hours=1)
EXECUTION_GRACE = timedelta(hours=24)


class ExecutionFlow:
    def __init__(
        self,
        steps: SessionSteps,
        renderer: MessageRenderer,
        timezone: str,
    ) -> None:
        self._steps = steps
        self._renderer = renderer
        self._zone = ZoneInfo(timezone)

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
        if time - REMINDER_LEAD > now:
            await self._steps.scheduler.schedule(
                Job(f"{record.id}:reminder", "commitment_reminder", record.id, time - REMINDER_LEAD)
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

    async def on_reminder(self, ctx: SessionContext) -> None:
        if ctx.view.state not in (SessionState.AGREED, SessionState.EXECUTING):
            return
        if ctx.view.agreed is None or ctx.view.undelivered:
            return
        when = meeting_time(ctx.view.agreed)
        if when is None or when <= self._steps.clock.now():
            return
        text = self._renderer.reminder(ctx.view.agreed)
        await self._steps.notify_owner(ctx.record, text)
        if await self._steps.window_open(ctx.record):
            try:
                await self._steps.sender.send_message(
                    ctx.record.counterpart_chat_id,
                    text,
                    business_connection_id=ctx.record.connection_id,
                )
            except SendRejected:
                logger.warning("reminder_not_delivered", sid=str(ctx.record.id))
