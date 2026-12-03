from datetime import datetime, timedelta
from uuid import UUID

import structlog
from pydantic import BaseModel

from envoy.app.execution_flow import ExecutionFlow
from envoy.app.meeting_bookings import Booking, MeetingBookings, meeting_interval
from envoy.app.personal_calendar import CalendarLinks, CalendarUnavailable, with_calendar
from envoy.app.personal_plan import PersonalAccess, PersonalPlans
from envoy.app.ports import BusinessConnectionRepository, Job, SessionRecord
from envoy.app.renderer import REPLY_PERMISSION, MessageRenderer
from envoy.app.session_flow import SessionFlow, session_id_for
from envoy.app.steps import SessionContext, SessionSteps
from envoy.app.window import REPLY_WINDOW
from envoy.domain.canonical import decode
from envoy.domain.events import (
    Decided,
    Delivered,
    Disclosed,
    MandateAttested,
    Outcome,
    SessionOpened,
)
from envoy.domain.ids import MandateId, SessionId, owner_for_user
from envoy.domain.offer import Offer
from envoy.domain.session import SessionState, SessionView
from envoy.domain.telegram import BusinessConnection, BusinessMessageUpdate
from envoy.mandate.compiler import CompiledMandate
from envoy.mandate.ports import StoredMandate
from envoy.security.authorizer import Action, Allow, AuthContext, Authorizer, Escalate
from envoy.telegram.ports import SendRejected

logger = structlog.get_logger()
MIRROR_WAIT = timedelta(seconds=3)


class MeetingRequest(BaseModel):
    connection: str
    initiator: int
    counterpart: int
    cause: int
    active_limit: int | None


class MeetingAgreement(MeetingRequest):
    peer_connection: str
    left_mandate: UUID
    right_mandate: UUID
    peer_limit: int | None
    offer: str
    deadline: datetime


def pair_id(user_id: int, chat_id: int) -> SessionId:
    first, second = sorted((user_id, chat_id))
    return session_id_for("shared-meeting", first, second)


def _common_offer(
    left: AuthContext, right: AuthContext, authorizer: Authorizer
) -> tuple[Offer | None, bool]:
    own, peer = left.mandate, right.mandate
    own_values, peer_values = own.utility.table(), peer.utility.table()
    own_mask, peer_mask = own.constraints.mask().ravel(), peer.constraints.mask()
    best: Offer | None = None
    best_score = (-1.0, -1.0)
    needs_confirmation = False
    for i, feasible in enumerate(own_mask):
        if not feasible:
            continue
        offer = own.grid.offer_at_flat(i)
        index = peer.grid.index_of(offer)
        if index is None or not peer_mask[index]:
            continue
        own_gain = float(own_values.flat[i]) - own.reservation
        peer_gain = float(peer_values[index]) - peer.reservation
        score = (min(own_gain, peer_gain), own_gain + peer_gain)
        if score[0] < 0 or score <= best_score:
            continue
        action = Action("accept_offer", offer=offer)
        verdicts = tuple(authorizer.authorize(action, side) for side in (left, right))
        if all(isinstance(verdict, Allow) for verdict in verdicts):
            best, best_score = offer, score
        elif all(
            isinstance(verdict, Allow) or verdict == Escalate("confirm_action")
            for verdict in verdicts
        ):
            needs_confirmation = True
    return best, needs_confirmation


class SharedMeetingFlow:
    def __init__(
        self,
        steps: SessionSteps,
        connections: BusinessConnectionRepository,
        sessions: SessionFlow,
        execution: ExecutionFlow,
        renderer: MessageRenderer,
        bookings: MeetingBookings,
        plans: PersonalPlans,
        access: PersonalAccess | None,
        calendar_links: CalendarLinks | None,
    ) -> None:
        self._steps = steps
        self._connections = connections
        self._sessions = sessions
        self._execution = execution
        self._renderer = renderer
        self._bookings = bookings
        self._plans = plans
        self._access = access
        self._calendar_links = calendar_links

    async def defer(self, update: BusinessMessageUpdate, limit: int | None) -> bool:
        if update.chat_id <= 0 or update.chat_id == update.user_id:
            return False
        if self._access is not None and not await self._access.allows(update.chat_id):
            return False
        peer = await self._steps.mandates.active(owner_for_user(update.chat_id))
        if peer is None or peer.mandate.template != "meeting":
            return False
        request = MeetingRequest(
            connection=update.connection_id,
            initiator=update.user_id,
            counterpart=update.chat_id,
            cause=update.update_id,
            active_limit=limit,
        )
        await self._steps.scheduler.schedule(
            Job(
                f"shared-meeting:{request.cause}",
                "shared_meeting",
                pair_id(request.initiator, request.counterpart),
                self._steps.clock.now() + MIRROR_WAIT,
                request.model_dump(mode="json"),
            )
        )
        return True

    async def _is_pending(self, job: Job) -> bool:
        return any(item.key == job.key for item in await self._steps.scheduler.pending(job.session))

    async def run(self, job: Job) -> None:
        if not await self._is_pending(job):
            return
        if "offer" in job.payload:
            await self._commit(MeetingAgreement.model_validate(dict(job.payload)))
        else:
            await self._prepare(job, MeetingRequest.model_validate(dict(job.payload)))
        await self._steps.scheduler.complete(job.key)

    async def stop(self, update: BusinessMessageUpdate) -> bool:
        canceled = await self._cancel_pending(pair_id(update.user_id, update.chat_id))
        record = await self._steps.sessions.find_active(update.connection_id, update.chat_id)
        if record is None or record.shared_with is None:
            return canceled and record is None
        await self._close(record, "owner_stopped")
        return True

    async def disconnect(self, record: SessionRecord, owner: int) -> None:
        await self._cancel_pending(pair_id(owner, record.counterpart_chat_id))
        await self._close(record, "business_disconnected")

    async def _cancel_pending(self, group: SessionId) -> bool:
        jobs = await self._steps.scheduler.pending(group)
        for job in jobs:
            if "offer" in job.payload:
                await self._release(MeetingAgreement.model_validate(dict(job.payload)))
            await self._steps.scheduler.complete(job.key)
        return bool(jobs)

    async def _release(self, agreement: MeetingAgreement) -> None:
        for owner, identity in self._booking_keys(agreement):
            await self._bookings.release(owner, identity)

    async def _close(self, record: SessionRecord, reason: str) -> None:
        assert record.shared_with is not None
        peer = await self._steps.sessions.get(record.shared_with)
        for side in (peer, record):
            if side is None:
                continue
            await self._bookings.release(side.owner_id, side.id)
            if side.closed_at is not None:
                continue
            ctx = await self._steps.load(side)
            if ctx.has(SessionOpened):
                await self._steps.close(ctx, Outcome.rejected, reason)
            else:
                await self._steps.sessions.mark_closed(side.id, self._steps.clock.now())
            await self._steps.notify_owner(side, "Совместная встреча отменена.", main_chat=True)

    async def _prepare(self, job: Job, request: MeetingRequest) -> None:
        steps = self._steps
        connection = await self._connections.get(request.connection)
        if connection is None:
            return
        if not connection.can_reply:
            await self._notice(connection, REPLY_PERMISSION)
            return
        if self._access is not None and not await self._access.allows(request.initiator):
            return
        peer = await self._connections.recent_chat(
            request.counterpart, request.initiator, steps.clock.now() - REPLY_WINDOW
        )
        if peer is None:
            logger.info("shared_meeting_fallback", sid=str(job.session), reason="peer_chat_unseen")
            await self._sessions.open(
                connection, request.counterpart, request.cause, active_limit=request.active_limit
            )
            return
        if self._access is not None and not await self._access.allows(request.counterpart):
            return
        left = await steps.mandates.active(owner_for_user(request.initiator))
        right = await steps.mandates.active(owner_for_user(request.counterpart))
        if (
            left is None
            or right is None
            or left.mandate.template != "meeting"
            or right.mandate.template != "meeting"
        ):
            await self._notice(connection, "У одного из участников нет активных условий встречи.")
            return
        if await self._has_active(connection, peer):
            await self._notice(connection, "В этом чате уже есть активная встреча или переговоры.")
            return
        peer_limit = (
            None
            if self._access is not None and await self._access.is_admin(request.counterpart)
            else (await self._plans.for_user(request.counterpart)).active_meetings
        )
        if await self._at_limit(request.initiator, request.active_limit) or await self._at_limit(
            request.counterpart, peer_limit
        ):
            await self._notice(
                connection, "Достигнут лимит активных встреч у одного из участников."
            )
            return
        now = steps.clock.now()
        try:
            own = await self._compile(left, now)
            other = await self._compile(right, now)
        except CalendarUnavailable:
            await self._notice(
                connection, "Не удалось проверить доступность участников. Попробуйте позже."
            )
            return
        view = SessionView(state=SessionState.NEGOTIATING, disclosed=True)
        offer, needs_confirmation = _common_offer(
            AuthContext(view, own, request.counterpart, now, True),
            AuthContext(view, other, request.initiator, now, True),
            steps.authorizer,
        )
        if offer is None:
            await self._notice(
                connection,
                (
                    "Общий вариант требует ручного подтверждения по условиям одного из участников."
                    if needs_confirmation
                    else "Нет общего варианта с учётом времени, места и условий обоих участников."
                ),
            )
            return
        agreement = MeetingAgreement(
            **request.model_dump(),
            peer_connection=peer.id,
            left_mandate=left.id,
            right_mandate=right.id,
            peer_limit=peer_limit,
            offer=offer.canonical_bytes().hex(),
            deadline=now
            + min(left.mandate.limits.session_deadline, right.mandate.limits.session_deadline),
        )
        await steps.scheduler.schedule(
            Job(f"{job.key}:commit", job.kind, job.session, now, agreement.model_dump(mode="json"))
        )

    async def _compile(self, stored: StoredMandate, now: datetime) -> CompiledMandate:
        return await with_calendar(
            self._calendar_links,
            stored.owner,
            stored.mandate,
            self._steps.compile(stored),
            now=now,
            bookings=self._bookings,
        )

    async def _at_limit(self, user_id: int, limit: int | None) -> bool:
        return (
            limit is not None
            and await self._steps.sessions.count_active(owner_for_user(user_id)) >= limit
        )

    async def _has_active(self, left: BusinessConnection, right: BusinessConnection) -> bool:
        return (
            await self._steps.sessions.find_active(left.id, right.owner_user_id) is not None
            or await self._steps.sessions.find_active(right.id, left.owner_user_id) is not None
        )

    @staticmethod
    def _booking_keys(agreement: MeetingAgreement) -> tuple[Booking, Booking]:
        return (
            (
                owner_for_user(agreement.initiator),
                session_id_for(agreement.connection, agreement.counterpart, agreement.cause),
            ),
            (
                owner_for_user(agreement.counterpart),
                session_id_for(agreement.peer_connection, agreement.initiator, agreement.cause),
            ),
        )

    async def _commit(self, agreement: MeetingAgreement) -> None:
        steps = self._steps
        left = await self._connections.get(agreement.connection)
        right = await self._connections.get(agreement.peer_connection)
        first, second = self._booking_keys(agreement)
        left_record = await steps.sessions.get(first[1])
        right_record = await steps.sessions.get(second[1])
        if left is None or right is None or not left.can_reply or not right.can_reply:
            record = left_record or right_record
            if record is not None:
                await self._close(record, "business_disconnected")
            await self._release(agreement)
            return
        offer = Offer(values=decode(bytes.fromhex(agreement.offer)))
        if any(
            record is not None and record.closed_at is not None
            for record in (left_record, right_record)
        ):
            return
        if left_record is None and right_record is None:
            if not await self._still_authorized(agreement, left, right):
                await self._release(agreement)
                await self._notice(
                    left, "Условия или доступность участников изменились. Повторите /envoy."
                )
                return
            interval = meeting_interval(offer)
            if (
                interval is None
                or interval[0] <= steps.clock.now()
                or not await self._bookings.reserve_pair(first, second, interval)
            ):
                await self._notice(left, "Выбранное время уже недоступно. Повторите /envoy.")
                return
        first_ctx = await self._record(
            left_record
            or SessionRecord(
                first[1],
                first[0],
                MandateId(agreement.left_mandate),
                left.id,
                right.owner_user_id,
                left.user_chat_id,
                None,
                agreement.deadline,
                shared_with=second[1],
            ),
            offer,
            agreement.cause,
        )
        second_ctx = await self._record(
            right_record
            or SessionRecord(
                second[1],
                second[0],
                MandateId(agreement.right_mandate),
                right.id,
                left.owner_user_id,
                right.user_chat_id,
                None,
                agreement.deadline,
                shared_with=first[1],
            ),
            offer,
            agreement.cause,
        )
        delivered = first_ctx.find(Delivered, agreement.cause) or second_ctx.find(
            Delivered, agreement.cause
        )
        if delivered is None:
            message_id = 0
            try:
                sent = await steps.sender.send_message(
                    left.owner_user_id,
                    "Envoy согласовал встречу по условиям обоих участников.\n\n"
                    f"{self._renderer.accept(offer)}",
                    business_connection_id=right.id,
                )
                message_id = sent.message_id
            except SendRejected:
                logger.warning("shared_meeting_chat_notice_failed", sid=str(first[1]))
            delivered = Delivered(cause=agreement.cause, message_id=message_id)
        for ctx in (first_ctx, second_ctx):
            if ctx.find(Delivered, agreement.cause) is None:
                await steps.append(ctx, delivered)
                await self._execution.notify_meeting(ctx.record, self._renderer.deal_summary(offer))
            await self._execution.schedule(ctx)

    async def _still_authorized(
        self, agreement: MeetingAgreement, left: BusinessConnection, right: BusinessConnection
    ) -> bool:
        if await self._has_active(left, right):
            return False
        for connection, expected, limit in (
            (left, agreement.left_mandate, agreement.active_limit),
            (right, agreement.right_mandate, agreement.peer_limit),
        ):
            user_id = connection.owner_user_id
            if (
                self._access is not None and not await self._access.allows(user_id)
            ) or await self._at_limit(user_id, limit):
                return False
            current = await self._steps.mandates.active(owner_for_user(user_id))
            if current is None or current.id != expected:
                return False
        return True

    async def _record(self, record: SessionRecord, offer: Offer, cause: int) -> SessionContext:
        steps = self._steps
        if await steps.sessions.get(record.id) is None:
            await steps.sessions.create(record)
        ctx = await steps.load(record)
        if not ctx.has(SessionOpened):
            await steps.append(
                ctx,
                SessionOpened(
                    owner_id=record.owner_id,
                    mandate_id=record.mandate_id,
                    connection_id=record.connection_id,
                    counterpart_chat_id=record.counterpart_chat_id,
                    owner_chat_id=record.owner_chat_id,
                    topic_id=None,
                    deadline=record.deadline,
                ),
            )
        if not ctx.has(MandateAttested):
            await steps.append(
                ctx,
                MandateAttested(
                    mandate_id=ctx.stored.id,
                    version=ctx.stored.version,
                    attestation=ctx.stored.attestation,
                ),
            )
        if not ctx.has(Disclosed):
            await steps.append(ctx, Disclosed())
        if ctx.find(Decided, cause) is None:
            await steps.append(
                ctx, Decided(cause=cause, kind="accept_offer", offer=offer, verdict="allow")
            )
        await steps.sessions.mark_agreed(record.id, steps.clock.now())
        return ctx

    async def _notice(self, connection: BusinessConnection, text: str) -> None:
        try:
            await self._steps.sender.send_message(connection.user_chat_id, text)
        except SendRejected:
            logger.warning("shared_meeting_owner_notice_failed")
