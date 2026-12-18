import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil
from typing import Literal
from uuid import UUID

import structlog
from pydantic import BaseModel

from envoy.app.execution_flow import ExecutionFlow
from envoy.app.meeting_bookings import Booking, MeetingBookings, meeting_interval
from envoy.app.meeting_details import offer_minutes, suggested_meeting_title, with_meeting_duration
from envoy.app.meeting_input import MeetingInput, MeetingInputStore
from envoy.app.meeting_preferences import MeetingPreferenceStore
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
from envoy.domain.meeting import DEFAULT_MEETING_MINUTES, meeting_minutes, meeting_title, place_key
from envoy.domain.offer import Offer
from envoy.domain.session import SessionState, SessionView
from envoy.domain.telegram import (
    BusinessConnection,
    BusinessMessageUpdate,
    InlineButton,
    ReplyMarkup,
)
from envoy.llm.translator import LlmTranslator
from envoy.mandate.compiler import CompiledMandate, compile_mandate
from envoy.mandate.ports import StoredMandate
from envoy.mandate.schema import DatetimeIssue
from envoy.security.authorizer import Action, Allow, AuthContext, Authorizer, Escalate
from envoy.telegram.formatting import heading_entities
from envoy.telegram.ports import CallbackAnswerer, SendRejected

logger = structlog.get_logger()
MIRROR_WAIT = timedelta(seconds=3)
type MeetingTerm = Literal["time", "place"]


class MeetingRequest(BaseModel):
    connection: str
    initiator: int
    counterpart: int
    cause: int
    active_limit: int | None
    title: str | None = None


class MeetingAgreement(MeetingRequest):
    peer_connection: str
    left_mandate: UUID
    right_mandate: UUID
    peer_limit: int | None
    offer: str
    deadline: datetime
    duration_minutes: int | None = None
    required: tuple[int, ...] = ()
    approved: tuple[int, ...] = ()
    revision: int | None = None
    rejected_times: tuple[datetime, ...] = ()
    rejected_places: tuple[str, ...] = ()
    automatic_title: bool = False

    @property
    def ready(self) -> bool:
        return self.title is not None and set(self.required) <= set(self.approved)


@dataclass(frozen=True)
class SharedOption:
    offer: Offer
    scores: tuple[float, float]
    required: tuple[int, ...]


def pair_id(user_id: int, chat_id: int) -> SessionId:
    first, second = sorted((user_id, chat_id))
    return session_id_for("shared-meeting", first, second)


def _common_offer(
    left: AuthContext,
    right: AuthContext,
    authorizer: Authorizer,
    *,
    agreement: MeetingAgreement | None = None,
    preserve: tuple[MeetingTerm, ...] = (),
) -> SharedOption | None:
    own, peer = left.mandate, right.mandate
    own_values, peer_values = own.utility.table(), peer.utility.table()
    own_mask, peer_mask = own.constraints.mask().ravel(), peer.constraints.mask()
    best: SharedOption | None = None
    best_score = (0, -1.0, -1.0)
    reference = Offer(values=decode(bytes.fromhex(agreement.offer))) if agreement else None
    rejected_times = set(agreement.rejected_times) if agreement else set()
    rejected_places = set(agreement.rejected_places) if agreement else set()
    for i, feasible in enumerate(own_mask):
        if not feasible:
            continue
        offer = own.grid.offer_at_flat(i)
        start, place = offer.values.get("time"), offer.values.get("place")
        if (
            start in rejected_times
            or isinstance(place, str)
            and place_key(place) in rejected_places
        ):
            continue
        index = peer.grid.index_of(offer)
        if index is None or not peer_mask[index]:
            continue
        own_gain = float(own_values.flat[i]) - own.reservation
        peer_gain = float(peer_values[index]) - peer.reservation
        preserved = (
            sum(offer.values.get(term) == reference.values.get(term) for term in preserve)
            if reference is not None
            else 0
        )
        score = (preserved, min(own_gain, peer_gain), own_gain + peer_gain)
        if score[1] < 0 or score <= best_score:
            continue
        action = Action("accept_offer", offer=offer)
        verdicts = tuple(authorizer.authorize(action, side) for side in (left, right))
        if all(
            isinstance(verdict, Allow) or verdict == Escalate("confirm_action")
            for verdict in verdicts
        ):
            required = tuple(
                owner
                for owner, verdict in zip(
                    (right.counterpart_id, left.counterpart_id), verdicts, strict=True
                )
                if isinstance(verdict, Escalate)
            )
            best, best_score = SharedOption(offer, (own_gain, peer_gain), required), score
    return best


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
        preferences: MeetingPreferenceStore,
        translator: LlmTranslator,
        answerer: CallbackAnswerer,
        inputs: MeetingInputStore,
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
        self._preferences = preferences
        self._translator = translator
        self._answerer = answerer
        self.inputs = inputs

    async def defer(self, update: BusinessMessageUpdate, limit: int | None) -> bool:
        if update.chat_id <= 0 or update.chat_id == update.user_id:
            return False
        if self._access is not None and not await self._access.allows(update.chat_id):
            return False
        peer = await self._steps.mandates.active(owner_for_user(update.chat_id))
        if peer is None or peer.mandate.template != "meeting":
            return False
        parts = (update.text or "").split(maxsplit=1)
        request = MeetingRequest(
            connection=update.connection_id,
            initiator=update.user_id,
            counterpart=update.chat_id,
            cause=update.update_id,
            active_limit=limit,
            title=meeting_title(parts[1]) if len(parts) == 2 else None,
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
        if ":review:" in job.key:
            agreement = MeetingAgreement.model_validate(dict(job.payload))
            connection = await self._connections.get(agreement.connection)
            if connection is not None:
                await self._notice(connection, "Время подтверждения встречи истекло.")
        elif "offer" in job.payload:
            await self._commit(MeetingAgreement.model_validate(dict(job.payload)))
        else:
            await self._prepare(job, MeetingRequest.model_validate(dict(job.payload)))
        await self._steps.scheduler.complete(job.key)

    async def pending_cause(self, owner: int, peer: int) -> int | None:
        jobs = await self._steps.scheduler.pending(pair_id(owner, peer))
        return max((int(job.key.split(":")[1]) for job in jobs), default=None)

    async def stop(self, update: BusinessMessageUpdate) -> bool:
        canceled = await self._cancel_pending(pair_id(update.user_id, update.chat_id))
        record = await self._steps.sessions.find_active(update.connection_id, update.chat_id)
        if record is None or record.shared_with is None:
            return canceled and record is None
        if not await self._execution.cancel(record):
            await self._close(record, "owner_stopped")
        return True

    async def disconnect(self, record: SessionRecord, owner: int) -> None:
        await self._cancel_pending(pair_id(owner, record.counterpart_chat_id))
        await self._close(record, "business_disconnected")

    async def _cancel_pending(self, group: SessionId) -> bool:
        jobs = await self._steps.scheduler.pending(group)
        for job in jobs:
            if "offer" in job.payload and ":review:" not in job.key:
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
                connection,
                request.counterpart,
                request.cause,
                active_limit=request.active_limit,
                title=request.title,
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
        if await self._has_active(connection, peer) or any(
            item.key != job.key and "offer" in item.payload
            for item in await steps.scheduler.pending(job.session)
        ):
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
            option = await self._select(request, left, right, now)
        except CalendarUnavailable:
            await self._notice(
                connection, "Не удалось проверить доступность участников. Попробуйте позже."
            )
            return
        if option is None:
            await self._notice(
                connection,
                "Нет общего варианта с учётом времени, места и условий обоих участников.",
            )
            return
        preferences = await self._preferences.get(left.owner)
        automatic_title = request.title is None and preferences.get("auto_meeting_title", False)
        agreement = MeetingAgreement(
            **request.model_dump(exclude={"title"}),
            title=suggested_meeting_title(option.offer) if automatic_title else request.title,
            automatic_title=automatic_title,
            peer_connection=peer.id,
            left_mandate=left.id,
            right_mandate=right.id,
            peer_limit=peer_limit,
            offer=option.offer.canonical_bytes().hex(),
            duration_minutes=offer_minutes(option.offer),
            required=option.required,
            revision=request.cause,
            deadline=now
            + min(left.mandate.limits.session_deadline, right.mandate.limits.session_deadline),
        )
        await self._advance(agreement)

    async def _compile(
        self,
        stored: StoredMandate,
        now: datetime,
        minutes: int | None,
        session: SessionId | None = None,
    ) -> CompiledMandate:
        mandate = (
            stored.mandate if minutes is None else with_meeting_duration(stored.mandate, minutes)
        )
        return await with_calendar(
            self._calendar_links,
            stored.owner,
            mandate,
            self._steps.compile(stored) if minutes is None else compile_mandate(mandate),
            now=now,
            bookings=self._bookings,
            session=session,
            use_snapshot=session is None,
        )

    async def _select(
        self,
        request: MeetingRequest,
        left: StoredMandate,
        right: StoredMandate,
        now: datetime,
        minutes: int | None = None,
        preserve: tuple[MeetingTerm, ...] = (),
    ) -> SharedOption | None:
        preferences = [await self._preferences.get(side.owner) for side in (left, right)]
        preferred = [
            item.get("default_duration_minutes", DEFAULT_MEETING_MINUTES) for item in preferences
        ]
        limits = [
            max(
                (
                    (end - start) // timedelta(minutes=1)
                    for issue in side.mandate.issues
                    if isinstance(issue, DatetimeIssue) and issue.id == "time"
                    for start, end in issue.end_times().items()
                    if end is not None
                ),
                default=max(preferred),
            )
            for side in (left, right)
        ]
        fallback = max(1, min(15, *limits))
        lengths = (
            (minutes,)
            if minutes is not None
            else tuple(dict.fromkeys((*preferred, min(*preferred, *limits), fallback)))
        )
        owners = (request.initiator, request.counterpart)
        required = {
            owner
            for owner, pref in zip(owners, preferences, strict=True)
            if pref.get("confirm_before_agreeing")
        }
        view = SessionView(state=SessionState.NEGOTIATING, disclosed=True)
        options: list[tuple[int, SharedOption]] = []
        for length in lengths:
            if length < 1:
                continue
            own, peer = await asyncio.gather(
                self._compile(left, now, length),
                self._compile(right, now, length),
            )
            option = _common_offer(
                AuthContext(view, own, request.counterpart, now, True),
                AuthContext(view, peer, request.initiator, now, True),
                self._steps.authorizer,
                agreement=request if isinstance(request, MeetingAgreement) else None,
                preserve=preserve,
            )
            if option is not None:
                options.append(
                    (
                        length,
                        SharedOption(
                            option.offer,
                            option.scores,
                            tuple(sorted(required.union(option.required))),
                        ),
                    )
                )
        if not options:
            return None
        options.sort(
            key=lambda item: (
                sum(abs(item[0] - value) for value in preferred),
                -min(item[1].scores),
                -sum(item[1].scores),
            )
        )
        index = 0
        if len(options) > 1:
            try:
                async with asyncio.timeout(2):
                    choice = await self._translator.choose_shared_meeting(
                        {
                            "meeting_title": request.title,
                            "preferred_minutes": preferred,
                            "options": [
                                {
                                    "id": index,
                                    "duration_minutes": length,
                                    "scores": option.scores,
                                    "terms": option.offer.model_dump(mode="json")["values"],
                                }
                                for index, (length, option) in enumerate(options)
                            ],
                        }
                    )
            except TimeoutError:
                choice = None
            if choice is not None and choice < len(options):
                index = choice
        return options[index][1]

    async def _advance(self, agreement: MeetingAgreement, *, transition: int | None = None) -> None:
        steps = self._steps
        group = pair_id(agreement.initiator, agreement.counterpart)
        key = f"shared-meeting:{agreement.cause}"
        if agreement.ready:
            key += ":commit"
            run_at = steps.clock.now()
        else:
            interval = meeting_interval(Offer(values=decode(bytes.fromhex(agreement.offer))))
            assert interval is not None
            key += f":review:{transition if transition is not None else agreement.cause}"
            run_at = min(agreement.deadline, interval[0])
        await steps.scheduler.schedule(
            Job(key, "shared_meeting", group, run_at, agreement.model_dump(mode="json"))
        )
        for pending in await steps.scheduler.pending(group):
            if (
                pending.key.startswith(f"shared-meeting:{agreement.cause}:review:")
                and pending.key != key
            ):
                await steps.scheduler.complete(pending.key)
        if not agreement.ready:
            await self._prompt(agreement)

    async def _prompt(self, agreement: MeetingAgreement) -> None:
        offer = Offer(values=decode(bytes.fromhex(agreement.offer)))
        for owner, other, connection_id in (
            (agreement.initiator, agreement.counterpart, agreement.connection),
            (agreement.counterpart, agreement.initiator, agreement.peer_connection),
        ):
            connection = await self._connections.get(connection_id)
            if connection is None:
                continue
            lines = [
                self._execution.counterpart_card(
                    offer, agreement.title, heading="Согласование встречи"
                )
            ]
            buttons: list[tuple[InlineButton, ...]] = []
            callback = f"meeting:{other}:{agreement.revision}"
            if agreement.title is None and owner == agreement.initiator:
                lines.append("Назовите встречу")
                buttons.append((InlineButton("Задать название", f"{callback}:name", "primary"),))
            if owner in agreement.required and owner not in agreement.approved:
                buttons.append(
                    (
                        InlineButton("Подтвердить", f"{callback}:keep", "success"),
                        InlineButton("Изменить длительность", f"{callback}:edit"),
                    )
                )
                buttons.append(
                    (
                        InlineButton("Другое время", f"{callback}:time"),
                        InlineButton("Другое место", f"{callback}:place"),
                    )
                )
            if buttons:
                buttons.append((InlineButton("Отменить встречу", f"{callback}:cancel", "danger"),))
                await self._notice(
                    connection,
                    "\n\n".join(lines),
                    ReplyMarkup(tuple(buttons), rich=True, allow_fallback=False),
                )

    async def answer_callback(self, callback_id: str) -> None:
        await self._answerer.answer_callback(callback_id)

    async def review(
        self,
        owner: int,
        peer: int,
        revision: int,
        command: str,
        argument: str,
        trigger: int,
        *,
        callback_id: str | None = None,
    ) -> bool:
        steps = self._steps
        jobs = await steps.scheduler.pending(pair_id(owner, peer))
        reviews = [job for job in jobs if ":review:" in job.key]
        if not reviews:
            if callback_id is not None:
                await self.answer_callback(callback_id)
            await steps.sender.send_message(owner, "Это предложение встречи уже закрыто.")
            return True
        job = max(reviews, key=lambda item: int(item.key.rsplit(":", 1)[1]))
        agreement = MeetingAgreement.model_validate(dict(job.payload))
        if revision != agreement.revision or steps.clock.now() >= job.run_at:
            if callback_id is not None:
                await self.answer_callback(callback_id)
            await steps.sender.send_message(owner, "Это предложение устарело.")
            return True
        needs_title = command == "name" and owner == agreement.initiator and agreement.title is None
        if callback_id is not None and not (needs_title and not argument):
            await self.answer_callback(callback_id)
        if command == "cancel" and not argument:
            await self._cancel_pending(job.session)
            for connection_id in (agreement.connection, agreement.peer_connection):
                connection = await self._connections.get(connection_id)
                if connection is not None:
                    await self._notice(connection, "Предложение встречи отменено.")
            return True
        if not argument and (needs_title or (command == "edit" and owner in agreement.required)):
            state = MeetingInput(
                peer=peer, revision=revision, field="title" if command == "name" else "duration"
            )
            await self.inputs.set_input(
                owner, state, max(1, ceil((job.run_at - steps.clock.now()).total_seconds()))
            )
            prompt = (
                "Введите название встречи."
                if state.field == "title"
                else "Введите длительность от 1 до 720 минут. Например, 45 минут."
            )
            if callback_id is not None and state.field == "title":
                await self._answerer.answer_callback(callback_id, prompt, show_alert=True)
            else:
                await steps.sender.send_message(owner, prompt)
            return True
        if command == "title" and owner == agreement.initiator and agreement.title is None:
            title = meeting_title(argument)
            if title is None:
                await steps.sender.send_message(owner, "Укажите название встречи.")
                return False
            agreement.title = title
        elif command == "keep" and owner in agreement.required and not argument:
            agreement.approved = tuple(sorted(set(agreement.approved) | {owner}))
        elif owner in agreement.required and (
            command == "duration" or command in {"time", "place"} and not argument
        ):
            minutes = (
                meeting_minutes(argument) if command == "duration" else agreement.duration_minutes
            )
            if command == "duration" and minutes is None:
                await steps.sender.send_message(owner, "Укажите длительность от 1 до 720 минут.")
                return False
            left = await steps.mandates.active(owner_for_user(agreement.initiator))
            right = await steps.mandates.active(owner_for_user(agreement.counterpart))
            if (
                left is None
                or right is None
                or left.id != agreement.left_mandate
                or right.id != agreement.right_mandate
            ):
                await steps.sender.send_message(
                    owner, "Условия встречи изменились. Повторите /envoy."
                )
                return True
            current = Offer(values=decode(bytes.fromhex(agreement.offer)))
            preserve: tuple[MeetingTerm, ...] = ("time", "place")
            if command == "time" and isinstance(start := current.values.get("time"), datetime):
                agreement.rejected_times += (start,)
                preserve = ("place",)
            elif command == "place" and isinstance(place := current.values.get("place"), str):
                agreement.rejected_places += (place_key(place),)
                preserve = ("time",)
            try:
                option = await self._select(
                    agreement, left, right, steps.clock.now(), minutes, preserve
                )
            except CalendarUnavailable:
                await steps.sender.send_message(
                    owner, "Не удалось проверить доступность участников."
                )
                return False
            if option is None:
                message = {
                    "duration": "Общего окна на такую длительность нет.",
                    "time": "Другого общего времени пока нет.",
                    "place": "Другого общего места пока нет.",
                }[command]
                await steps.sender.send_message(owner, message)
                return command != "duration"
            agreement.offer = option.offer.canonical_bytes().hex()
            agreement.duration_minutes = offer_minutes(option.offer)
            if agreement.automatic_title:
                agreement.title = suggested_meeting_title(option.offer)
            agreement.required = tuple(sorted(set(option.required) | {owner}))
            agreement.approved = ()
            agreement.revision = trigger
        else:
            await steps.sender.send_message(owner, "Это действие недоступно для данной встречи.")
            return True
        await self._advance(agreement, transition=trigger)
        await steps.sender.send_message(owner, "Ответ принят.")
        return True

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
            try:
                authorized = await self._still_authorized(agreement, left, right, offer)
            except CalendarUnavailable:
                authorized = False
            if not authorized:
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
            agreement.title,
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
            agreement.title,
        )
        delivered = first_ctx.find(Delivered, agreement.cause) or second_ctx.find(
            Delivered, agreement.cause
        )
        if delivered is None:
            message_id = 0
            try:
                title = f"\nНазвание — {agreement.title}" if agreement.title else ""
                sent = await steps.sender.send_message(
                    left.owner_user_id,
                    "Envoy согласовал встречу по условиям обоих участников.\n\n"
                    f"{self._renderer.accept(offer)}{title}",
                    business_connection_id=right.id,
                )
                message_id = sent.message_id
            except SendRejected:
                logger.warning("shared_meeting_chat_notice_failed", sid=str(first[1]))
            delivered = Delivered(cause=agreement.cause, message_id=message_id)
        for ctx in (first_ctx, second_ctx):
            if ctx.find(Delivered, agreement.cause) is None:
                await steps.append(ctx, delivered)
                await self._execution.notify_meeting(
                    ctx.record, self._renderer.deal_summary(offer), title=agreement.title
                )
            await self._execution.schedule(ctx)

    async def _still_authorized(
        self,
        agreement: MeetingAgreement,
        left: BusinessConnection,
        right: BusinessConnection,
        offer: Offer,
    ) -> bool:
        now = self._steps.clock.now()
        if now >= agreement.deadline or await self._has_active(left, right):
            return False
        view = SessionView(state=SessionState.NEGOTIATING, disclosed=True)
        for connection, counterpart, expected, limit in (
            (left, right, agreement.left_mandate, agreement.active_limit),
            (right, left, agreement.right_mandate, agreement.peer_limit),
        ):
            user_id = connection.owner_user_id
            if (
                self._access is not None and not await self._access.allows(user_id)
            ) or await self._at_limit(user_id, limit):
                return False
            current = await self._steps.mandates.active(owner_for_user(user_id))
            if current is None or current.id != expected:
                return False
            preferences = await self._preferences.get(current.owner)
            approved = user_id in agreement.approved
            if preferences.get("confirm_before_agreeing") and not approved:
                return False
            session = session_id_for(connection.id, counterpart.owner_user_id, agreement.cause)
            compiled = await self._compile(current, now, agreement.duration_minutes, session)
            context = AuthContext(
                view,
                compiled,
                counterpart.owner_user_id,
                now,
                True,
                approved=frozenset({offer.hash()}) if approved else frozenset(),
            )
            if not isinstance(
                self._steps.authorizer.authorize(Action("accept_offer", offer), context), Allow
            ):
                return False
        return True

    async def _record(
        self, record: SessionRecord, offer: Offer, cause: int, title: str | None
    ) -> SessionContext:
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
                    title=title,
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

    async def _notice(
        self, connection: BusinessConnection, text: str, markup: ReplyMarkup | None = None
    ) -> None:
        try:
            await self._steps.sender.send_message(
                connection.user_chat_id,
                text,
                reply_markup=markup,
                entities=heading_entities(text) if markup is not None and markup.rich else (),
            )
        except SendRejected:
            logger.warning("shared_meeting_owner_notice_failed")
