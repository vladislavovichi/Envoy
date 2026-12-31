import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from math import ceil
from typing import Literal

import structlog

from envoy.app.delivery import deliver
from envoy.app.execution_flow import ExecutionFlow
from envoy.app.meeting_bookings import Booking, MeetingBookings, meeting_interval
from envoy.app.meeting_details import (
    meeting_starts,
    offer_minutes,
    suggested_meeting_title,
    with_meeting_duration,
)
from envoy.app.meeting_input import MeetingInput, MeetingInputStore
from envoy.app.meeting_preferences import (
    DEFAULT_CONFIRMATION_TIMEOUT_MINUTES,
    MeetingPreferenceStore,
    minimum_duration,
)
from envoy.app.personal_calendar import (
    CalendarLinks,
    CalendarUnavailable,
    calendar_meeting_starts,
    resolve_calendar_mandate,
    with_calendar,
)
from envoy.app.personal_plan import PersonalAccess, PersonalPlans
from envoy.app.ports import BusinessConnectionRepository, Job, SessionRecord
from envoy.app.renderer import REPLY_PERMISSION, MessageRenderer
from envoy.app.session_flow import SessionFlow, session_id_for
from envoy.app.shared_meeting_review import (
    MeetingAgreement,
    MeetingChoice,
    MeetingRequest,
    SharedMeetingCards,
)
from envoy.app.steps import SessionContext, SessionSteps
from envoy.app.window import REPLY_WINDOW
from envoy.domain.events import (
    Decided,
    Delivered,
    Disclosed,
    MandateAttested,
    Outcome,
    SessionOpened,
)
from envoy.domain.ids import MandateId, SessionId, owner_for_user
from envoy.domain.meeting import (
    DEFAULT_MEETING_MINUTES,
    meeting_minutes,
    meeting_title,
    place_key,
)
from envoy.domain.offer import Offer
from envoy.domain.session import SessionState, SessionView
from envoy.domain.telegram import (
    BusinessConnection,
    BusinessMessageUpdate,
)
from envoy.llm.translator import LlmTranslator
from envoy.locale import tr
from envoy.mandate.compiler import CompiledMandate, compile_mandate
from envoy.mandate.ports import StoredMandate
from envoy.mandate.schema import DatetimeIssue, Issue, PlaceIssue
from envoy.security.authorizer import Action, Allow, AuthContext, Authorizer, Escalate
from envoy.telegram.ports import BusinessChatActivity, CallbackAnswerer, SendRejected

logger = structlog.get_logger()
MIRROR_WAIT = timedelta(seconds=3)
type MeetingTerm = Literal["time", "place"]


@dataclass(frozen=True)
class SharedOption:
    offer: Offer
    scores: tuple[float, float]
    required: tuple[int, ...]

    def choice(self) -> MeetingChoice:
        return MeetingChoice(offer=self.offer.canonical_bytes().hex(), required=self.required)


def pair_id(user_id: int, chat_id: int) -> SessionId:
    first, second = sorted((user_id, chat_id))
    return session_id_for("shared-meeting", first, second)


def _time_windows(stored: StoredMandate) -> dict[datetime, datetime | None]:
    return next(
        issue.end_times()
        for issue in stored.mandate.issues
        if isinstance(issue, DatetimeIssue) and issue.id == "time"
    )


def _calendar_probe_starts(
    windows: tuple[dict[datetime, datetime | None], dict[datetime, datetime | None]],
    now: datetime,
    duration: timedelta,
) -> tuple[datetime, ...]:
    candidates: set[datetime] = set()
    next_minute = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for own_start, own_end in windows[0].items():
        if own_end is None:
            continue
        for peer_start, peer_end in windows[1].items():
            if peer_end is None:
                continue
            start = max(own_start, peer_start, next_minute)
            last = min(own_end, peer_end) - duration
            if last < start:
                continue
            step = timedelta(minutes=max(15, ceil((last - start) / timedelta(minutes=1) / 16)))
            candidates.update(start + i * step for i in range((last - start) // step + 1))
            candidates.add(last)
    return tuple(sorted(candidates))


def _places(issues: tuple[Issue, ...]) -> tuple[str, ...]:
    return next(issue.choices for issue in issues if isinstance(issue, PlaceIssue))


def _with_place(offer: Offer, place: str) -> Offer:
    if offer.values.get("place") == place:
        return offer
    return Offer(values={**offer.values, "place": place})


def _place_aliases(choices: tuple[str, ...]) -> dict[str, str | None]:
    aliases: dict[str, str | None] = {}
    for label in choices:
        key = place_key(label)
        aliases[key] = None if key in aliases else label
    return aliases


def _matching_place(place: str, choices: tuple[str, ...]) -> str | None:
    if place in choices:
        return place
    return _place_aliases(choices).get(place_key(place))


def _required_confirmations(
    authorizer: Authorizer,
    left: AuthContext,
    right: AuthContext,
    own: Offer,
    peer: Offer,
    *,
    diagnostic_request: MeetingRequest | None = None,
) -> tuple[int, ...] | None:
    required = []
    for owner, context, offer in (
        (right.counterpart_id, left, own),
        (left.counterpart_id, right, peer),
    ):
        verdict = authorizer.authorize(Action("accept_offer", offer), context)
        if verdict == Escalate("confirm_action"):
            required.append(owner)
        elif not isinstance(verdict, Allow):
            if diagnostic_request is not None:
                logger.info(
                    "shared_meeting_proposal_rejected",
                    session_id=str(
                        pair_id(diagnostic_request.initiator, diagnostic_request.counterpart)
                    ),
                    update_id=diagnostic_request.cause,
                    participant="initiator" if context is left else "counterpart",
                    reason=verdict.reason,
                )
            return None
    return tuple(required)


def _common_offer(
    left: AuthContext,
    right: AuthContext,
    authorizer: Authorizer,
    *,
    agreement: MeetingAgreement | None = None,
    preserve: tuple[MeetingTerm, ...] = (),
    count: int = 1,
) -> list[SharedOption]:
    own, peer = left.mandate, right.mandate
    own_values, peer_values = own.utility.table(), peer.utility.table()
    own_mask, peer_mask = own.constraints.mask().ravel(), peer.constraints.mask()
    peer_places = _places(peer.grid.issues)
    exact_places = set(peer_places)
    peer_labels = _place_aliases(peer_places)
    aliases = {
        label: label if label in exact_places else peer_labels.get(place_key(label))
        for label in _places(own.grid.issues)
    }
    best: list[tuple[tuple[int, float, float], SharedOption]] = []
    reference = agreement.terms() if agreement else None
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
        if not isinstance(place, str) or (label := aliases[place]) is None:
            continue
        peer_offer = _with_place(offer, label)
        index = peer.grid.index_of(peer_offer)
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
        if score[1] < 0 or len(best) == count and score <= best[-1][0]:
            continue
        same_start = next(
            (j for j, (_, option) in enumerate(best) if option.offer.values.get("time") == start),
            None,
        )
        if same_start is not None and score <= best[same_start][0]:
            continue
        required = _required_confirmations(authorizer, left, right, offer, peer_offer)
        if required is not None:
            if same_start is not None:
                best.pop(same_start)
            best.append((score, SharedOption(offer, (own_gain, peer_gain), required)))
            best.sort(key=lambda item: item[0], reverse=True)
            del best[count:]
    return [option for _, option in best]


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
        miniapp_url: str | None = None,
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
        self._chat_activity = answerer if isinstance(answerer, BusinessChatActivity) else None
        self.inputs = inputs
        self._cards = SharedMeetingCards(steps, connections, execution, miniapp_url)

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
        logger.info(
            "shared_meeting_waiting_for_peer",
            step="wait_for_mirrored_update",
            session_id=str(pair_id(request.initiator, request.counterpart)),
            update_id=request.cause,
        )
        return True

    async def run(self, job: Job) -> None:
        pending = await self._steps.scheduler.pending(job.session)
        if (current := next((item for item in pending if item.key == job.key), None)) is None:
            return
        if ":review:" in current.key:
            agreement = MeetingAgreement.model_validate(dict(current.payload))
            await self._cards.expire(agreement)
        elif "offer" in current.payload:
            await self._commit(MeetingAgreement.model_validate(dict(current.payload)), current)
        else:
            await self._prepare(current, MeetingRequest.model_validate(dict(current.payload)))
        await self._steps.scheduler.complete(current.key)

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
            if "offer" in job.payload:
                agreement = MeetingAgreement.model_validate(dict(job.payload))
                if ":review:" not in job.key:
                    await self._release(agreement)
                await self._cards.finish(agreement, tr("shared_meeting.offer_cancelled"))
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
            await self._steps.notify_owner(side, tr("shared_meeting.cancelled"), main_chat=True)

    async def _prepare(self, job: Job, request: MeetingRequest) -> None:
        steps = self._steps
        log = logger.bind(session_id=str(job.session), update_id=request.cause, step="prepare")
        connection = await self._connections.get(request.connection)
        if connection is None:
            log.info("shared_meeting_skipped", reason="initiator_connection_missing")
            return
        if not connection.can_reply:
            log.info("shared_meeting_skipped", reason="initiator_cannot_reply")
            await self._notice(connection, REPLY_PERMISSION)
            return
        if self._access is not None and not await self._access.allows(request.initiator):
            log.info("shared_meeting_skipped", reason="initiator_access_required")
            return
        peer = await self._connections.recent_chat(
            request.counterpart, request.initiator, steps.clock.now() - REPLY_WINDOW
        )
        if peer is None:
            await self._open_human(connection, request, "no_recent_peer_chat")
            return
        if self._access is not None and not await self._access.allows(request.counterpart):
            await self._open_human(connection, request, "peer_access_required")
            return
        left = await steps.mandates.active(owner_for_user(request.initiator))
        right = await steps.mandates.active(owner_for_user(request.counterpart))
        if (
            left is None
            or right is None
            or left.mandate.template != "meeting"
            or right.mandate.template != "meeting"
        ):
            log.info("shared_meeting_skipped", reason="meeting_mandate_missing")
            await self._notice(connection, tr("shared_meeting.missing_terms"))
            return
        if await self._has_active(connection, peer) or any(
            item.key != job.key and "offer" in item.payload
            for item in await steps.scheduler.pending(job.session)
        ):
            log.info("shared_meeting_skipped", reason="meeting_already_active")
            await self._notice(connection, tr("shared_meeting.existing_meeting"))
            return
        peer_limit = (
            None
            if self._access is not None and await self._access.is_admin(request.counterpart)
            else (await self._plans.for_user(request.counterpart)).active_meetings
        )
        if await self._at_limit(request.initiator, request.active_limit) or await self._at_limit(
            request.counterpart, peer_limit
        ):
            log.info("shared_meeting_skipped", reason="active_meeting_limit")
            await self._notice(connection, tr("shared_meeting.limit"))
            return
        if not await self._peer_can_reply(peer, request.initiator):
            await self._open_human(connection, request, "peer_chat_unavailable")
            return
        log.info("meeting_route_selected", route="bot_bot", reason="peer_chat_available")
        now = steps.clock.now()
        try:
            options = await self._select(request, left, right, now)
        except CalendarUnavailable:
            log.info("shared_meeting_skipped", reason="calendar_unavailable")
            await self._notice(connection, tr("shared_meeting.calendar_retry"))
            return
        if not options:
            log.info("shared_meeting_skipped", reason="no_common_offer")
            await self._notice(
                connection,
                tr("shared_meeting.no_match"),
            )
            return
        option = options[0]
        left_preferences = await self._preferences.get(left.owner)
        right_preferences = await self._preferences.get(right.owner)
        automatic_title = request.title is None and left_preferences.get(
            "auto_meeting_title", False
        )
        agreement = MeetingAgreement(
            **request.model_dump(exclude={"title"}),
            title=suggested_meeting_title(option.offer) if automatic_title else request.title,
            peer_connection=peer.id,
            left_mandate=left.id,
            right_mandate=right.id,
            peer_limit=peer_limit,
            offer=option.offer.canonical_bytes().hex(),
            duration_minutes=offer_minutes(option.offer),
            required=option.required,
            revision=request.cause,
            deadline=now
            + min(
                left.mandate.limits.session_deadline,
                right.mandate.limits.session_deadline,
                *(
                    timedelta(
                        minutes=prefs.get(
                            "confirmation_timeout_minutes",
                            DEFAULT_CONFIRMATION_TIMEOUT_MINUTES,
                        )
                    )
                    for prefs in (left_preferences, right_preferences)
                ),
            ),
        )
        await self._advance(agreement)

    async def _peer_can_reply(self, connection: BusinessConnection, chat_id: int) -> bool:
        return connection.can_reply and (
            self._chat_activity is None
            or await self._chat_activity.send_business_typing(connection.id, chat_id)
        )

    async def _open_human(
        self, connection: BusinessConnection, request: MeetingRequest, reason: str
    ) -> None:
        logger.info(
            "shared_meeting_fallback",
            session_id=str(pair_id(request.initiator, request.counterpart)),
            update_id=request.cause,
            route="bot_human",
            reason=reason,
        )
        await self._sessions.open(
            connection,
            request.counterpart,
            request.cause,
            active_limit=request.active_limit,
            title=request.title,
        )

    async def _compile(
        self,
        stored: StoredMandate,
        now: datetime,
        minutes: int | None,
        session: SessionId | None = None,
        *,
        starts: tuple[datetime, ...] = (),
        calendar_resolved: bool = False,
    ) -> CompiledMandate:
        calendar_managed = calendar_resolved or stored.mandate.calendar_schedule is not None
        stored = await self._resolve(stored, now)
        mandate = (
            stored.mandate
            if minutes is None
            else with_meeting_duration(stored.mandate, minutes, starts=starts)
        )
        return await with_calendar(
            None if calendar_managed else self._calendar_links,
            stored.owner,
            mandate,
            compile_mandate(mandate),
            now=now,
            bookings=self._bookings,
            session=session,
            use_snapshot=session is None,
        )

    async def _resolve(self, stored: StoredMandate, now: datetime) -> StoredMandate:
        mandate = await resolve_calendar_mandate(
            self._calendar_links, stored.owner, stored.mandate, now
        )
        return stored if mandate is stored.mandate else replace(stored, mandate=mandate)

    async def _propose_option(
        self,
        request: MeetingRequest,
        left: StoredMandate,
        right: StoredMandate,
        now: datetime,
        preferred: list[int],
        minimum: int,
        calendar_managed: tuple[bool, bool],
    ) -> SharedOption | None:
        maximum = max(minimum, *preferred)
        windows = (_time_windows(left), _time_windows(right))
        places = (_places(left.mandate.issues), _places(right.mandate.issues))
        try:
            async with asyncio.timeout(30):
                proposal = await self._translator.propose_shared_meeting(
                    {
                        "meeting_title": request.title,
                        "now": now.isoformat(),
                        "minimum_minutes": minimum,
                        "maximum_minutes": maximum,
                        "participants": [
                            {
                                "preferred_minutes": minutes,
                                "times": [
                                    {
                                        "start": start.isoformat(),
                                        "end": end.isoformat() if end is not None else None,
                                    }
                                    for start, end in slots.items()
                                    if (end or start) > now
                                ],
                                "places": labels,
                            }
                            for minutes, slots, labels in zip(
                                preferred, windows, places, strict=True
                            )
                        ],
                    }
                )
        except TimeoutError:
            return None
        if (
            proposal is None
            or proposal.start <= now
            or not minimum <= proposal.duration_minutes <= maximum
        ):
            return None
        if (own_place := _matching_place(proposal.place, places[0])) is None or (
            peer_place := _matching_place(proposal.place, places[1])
        ) is None:
            return None
        start, length = proposal.start, proposal.duration_minutes
        duration = timedelta(minutes=length)
        if not all(
            any(
                (
                    begins <= start and end - start >= duration
                    if end is not None
                    else begins == start
                )
                for begins, end in slots.items()
            )
            for slots in windows
        ):
            return None
        own, peer = await asyncio.gather(
            self._compile(
                left, now, length, starts=(start,), calendar_resolved=calendar_managed[0]
            ),
            self._compile(
                right, now, length, starts=(start,), calendar_resolved=calendar_managed[1]
            ),
        )
        offer = Offer(values={"time": start, "end": start + duration, "place": own_place})
        peer_offer = _with_place(offer, peer_place)
        view = SessionView(state=SessionState.NEGOTIATING, disclosed=True)
        required = _required_confirmations(
            self._steps.authorizer,
            AuthContext(view, own, request.counterpart, now, True),
            AuthContext(view, peer, request.initiator, now, True),
            offer,
            peer_offer,
            diagnostic_request=request,
        )
        if required is None:
            return None
        return SharedOption(
            offer,
            (
                own.utility.value(offer) - own.reservation,
                peer.utility.value(peer_offer) - peer.reservation,
            ),
            required,
        )

    async def _select(
        self,
        request: MeetingRequest,
        left: StoredMandate,
        right: StoredMandate,
        now: datetime,
        minutes: int | None = None,
        preserve: tuple[MeetingTerm, ...] = (),
        *,
        count: int = 1,
        fresh: bool = False,
    ) -> list[SharedOption]:
        calendar_managed = (
            left.mandate.calendar_schedule is not None,
            right.mandate.calendar_schedule is not None,
        )
        left, right = await asyncio.gather(self._resolve(left, now), self._resolve(right, now))
        preferences = [await self._preferences.get(side.owner) for side in (left, right)]
        preferred = [
            item.get("default_duration_minutes", DEFAULT_MEETING_MINUTES) for item in preferences
        ]
        windows = (_time_windows(left), _time_windows(right))
        limits = [
            max(
                (
                    (end - start) // timedelta(minutes=1)
                    for start, end in slots.items()
                    if end is not None
                ),
                default=max(preferred),
            )
            for slots in windows
        ]
        minimum = max(minimum_duration(item) for item in preferences)
        shorter, longer = sorted(preferred)
        midpoint = (shorter + longer + 1) // 2
        lengths = (
            (minutes,)
            if minutes is not None
            else tuple(dict.fromkeys((midpoint, longer, shorter, min(longer, *limits), minimum)))
        )
        owners = (request.initiator, request.counterpart)
        required = {
            owner
            for owner, pref in zip(owners, preferences, strict=True)
            if pref.get("confirm_before_agreeing")
        }
        refresh_calendars = fresh
        if (
            minutes is None
            and not isinstance(request, MeetingAgreement)
            and not any(
                prefs.get("private_calendar")
                or (side.mandate.privacy is not None and side.mandate.privacy.psi_slots)
                for side, prefs in zip((left, right), preferences, strict=True)
            )
        ):
            option = await self._propose_option(
                request, left, right, now, preferred, minimum, calendar_managed
            )
            if option is not None:
                return [
                    SharedOption(
                        option.offer, option.scores, tuple(sorted(required.union(option.required)))
                    )
                ]
            # The model's proposal may have been rejected using a cached calendar snapshot.
            refresh_calendars = True
        view = SessionView(state=SessionState.NEGOTIATING, disclosed=True)
        next_minute = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
        starts = tuple(
            sorted(start for start in windows[0].keys() | windows[1].keys() if start > now)
        )
        if all(
            any(end is not None and start <= now < end for start, end in slots.items())
            for slots in windows
        ):
            starts = (next_minute, *starts)
        if isinstance(request, MeetingAgreement):
            current = request.terms().values.get("time")
            if isinstance(current, datetime) and current > now:
                starts = (*starts, current)
        options: list[tuple[int, SharedOption]] = []
        own_session, peer_session = (None, None)
        if fresh and isinstance(request, MeetingAgreement):
            own_session, peer_session = (session for _, session in self._booking_keys(request))
        own_free, peer_free, own_calendar, peer_calendar = await asyncio.gather(
            meeting_starts(left.mandate, now, self._bookings, left.owner, own_session),
            meeting_starts(right.mandate, now, self._bookings, right.owner, peer_session),
            calendar_meeting_starts(
                None if calendar_managed[0] else self._calendar_links,
                left.owner,
                windows[0],
                now,
                fresh=refresh_calendars,
            ),
            calendar_meeting_starts(
                None if calendar_managed[1] else self._calendar_links,
                right.owner,
                windows[1],
                now,
                fresh=refresh_calendars,
            ),
        )
        starts = (*starts, *own_free, *peer_free, *(own_calendar or ()), *(peer_calendar or ()))
        probe_calendar = own_calendar is None or peer_calendar is None
        for length in lengths:
            if length < minimum:
                continue
            # Try shorter fallbacks only when no duration in the preferred range fits.
            if minutes is None and length < shorter and options:
                continue
            candidates = (
                (*starts, *_calendar_probe_starts(windows, now, timedelta(minutes=length)))
                if probe_calendar
                else starts
            )
            own, peer = await asyncio.gather(
                self._compile(
                    left,
                    now,
                    length,
                    own_session,
                    starts=candidates,
                    calendar_resolved=calendar_managed[0],
                ),
                self._compile(
                    right,
                    now,
                    length,
                    peer_session,
                    starts=candidates,
                    calendar_resolved=calendar_managed[1],
                ),
            )
            for option in _common_offer(
                AuthContext(view, own, request.counterpart, now, True),
                AuthContext(view, peer, request.initiator, now, True),
                self._steps.authorizer,
                agreement=request if isinstance(request, MeetingAgreement) else None,
                preserve=preserve,
                count=count,
            ):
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
        if minutes is not None or not options:
            return [option for _, option in options]
        options.sort(
            key=lambda item: (
                -min(item[1].scores),
                -sum(item[1].scores),
                abs(item[0] - midpoint),
            )
        )
        return [options[0][1]]

    async def _advance(self, agreement: MeetingAgreement, *, transition: int | None = None) -> None:
        steps = self._steps
        group = pair_id(agreement.initiator, agreement.counterpart)
        phase = "commit" if agreement.ready else "review"
        prefix = f"shared-meeting:{agreement.cause}:"
        key = f"{prefix}{phase}:{transition if transition is not None else agreement.cause}"
        run_at = steps.clock.now() if agreement.ready else agreement.review_deadline
        job = Job(key, "shared_meeting", group, run_at, agreement.model_dump(mode="json"))
        await steps.scheduler.schedule(job)
        logger.info(
            "shared_meeting_next_step",
            session_id=str(group),
            update_id=agreement.cause,
            key=key,
            step="confirm" if agreement.ready else "review",
            approvals_remaining=len(set(agreement.required) - set(agreement.approved)),
            title_required=agreement.title is None,
        )
        for pending in await steps.scheduler.pending(group):
            if pending.key.startswith(prefix) and pending.key != key:
                await steps.scheduler.complete(pending.key)
        if not agreement.ready or agreement.cards:
            await self._cards.prompt(job, agreement)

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
        message_id: int | None = None,
    ) -> bool:
        steps = self._steps
        jobs = await steps.scheduler.pending(pair_id(owner, peer))
        reviews = [job for job in jobs if ":review:" in job.key]
        if not reviews:
            if callback_id is not None:
                await self.answer_callback(callback_id)
            if not any("offer" in job.payload for job in jobs):
                await steps.sender.send_message(owner, tr("shared_meeting.offer_closed"))
            return True
        job = max(reviews, key=lambda item: int(item.key.rsplit(":", 1)[1]))
        agreement = MeetingAgreement.model_validate(dict(job.payload))
        if steps.clock.now() >= job.run_at:
            if callback_id is not None:
                await self.answer_callback(callback_id)
            await self.run(job)
            return True
        if revision != agreement.revision:
            if callback_id is not None:
                await self._answerer.answer_callback(
                    callback_id, tr("shared_meeting.offer_reopened")
                )
            await self._cards.prompt(job, agreement, only=owner, reopen_message_id=message_id)
            return True
        needs_title = (
            not agreement.choices
            and agreement.recovery is None
            and owner == agreement.initiator
            and agreement.title is None
        )
        needs_answer = owner in agreement.required and owner not in agreement.approved
        if callback_id is not None and not (command == "name" and needs_title and not argument):
            await self.answer_callback(callback_id)
        if command == "cancel" and not argument:
            await self._cancel_pending(job.session)
            return True
        if agreement.recovery:
            if command == "retry" and not argument:
                await self._recover(agreement, trigger, shorten=agreement.recovery == "duration")
            return True
        if agreement.choices:
            if owner == agreement.chooser and command == "pick" and argument in {"0", "1", "2"}:
                index = int(argument)
                if index >= len(agreement.choices):
                    return True
                start = agreement.terms().values.get("time")
                if isinstance(start, datetime):
                    agreement.rejected_times += (start,)
                self._replace_offer(agreement, agreement.choices[index], trigger, owner)
            elif owner != agreement.chooser or command != "back" or argument:
                return True
            agreement.choices, agreement.chooser = (), None
            agreement.revision = trigger
        elif not argument and (
            command == "name" and needs_title or command == "edit" and needs_answer
        ):
            state = MeetingInput(
                peer=peer, revision=revision, field="title" if command == "name" else "duration"
            )
            await self.inputs.set_input(
                owner, state, max(1, ceil((job.run_at - steps.clock.now()).total_seconds()))
            )
            prompt = (
                tr("shared_meeting.ask_title")
                if state.field == "title"
                else tr("shared_meeting.ask_duration")
            )
            if callback_id is not None and state.field == "title":
                await self._answerer.answer_callback(callback_id, prompt, show_alert=True)
            else:
                await steps.sender.send_message(owner, prompt)
            return True
        elif command == "title" and needs_title:
            title = meeting_title(argument)
            if title is None:
                await steps.sender.send_message(owner, tr("shared_meeting.require_title"))
                return False
            agreement.title = title
        elif command == "keep" and needs_answer and not argument:
            agreement.approved = tuple(sorted((*agreement.approved, owner)))
        elif needs_answer and (
            command == "duration" or command in {"time", "place"} and not argument
        ):
            if not await self._change_terms(agreement, owner, command, argument, trigger):
                return command != "duration"
        else:
            return True
        await self._advance(agreement, transition=trigger)
        return True

    async def _change_terms(
        self,
        agreement: MeetingAgreement,
        owner: int,
        command: str,
        argument: str,
        trigger: int,
    ) -> bool:
        steps = self._steps
        minutes = meeting_minutes(argument) if command == "duration" else agreement.duration_minutes
        if command == "duration" and minutes is not None and minutes == agreement.duration_minutes:
            await steps.sender.send_message(
                owner, tr("shared_meeting.duration_unchanged", minutes=minutes)
            )
            return False
        if command == "duration" and minutes is None:
            await steps.sender.send_message(owner, tr("shared_meeting.require_duration"))
            return False
        mandates = await self._active_mandates(agreement)
        if mandates is None or tuple(side.id for side in mandates) != (
            agreement.left_mandate,
            agreement.right_mandate,
        ):
            await self._recover(agreement, trigger)
            return False
        if command == "duration" and minutes is not None:
            minimum = await self._minimum_duration(mandates)
            if minutes < minimum:
                await steps.sender.send_message(owner, tr("shared_meeting.duration_too_short"))
                return False
        current = agreement.terms()
        preserve: tuple[MeetingTerm, ...] = ("time", "place")
        search = agreement.model_copy()
        if command == "time" and isinstance(start := current.values.get("time"), datetime):
            search.rejected_times += (start,)
            preserve = ("place",)
        elif command == "place" and isinstance(place := current.values.get("place"), str):
            search.rejected_places += (place_key(place),)
            preserve = ("time",)
        try:
            now = steps.clock.now()
            if command == "time" and minutes is not None:
                options = await self._time_options(search, mandates, now, minutes)
            else:
                options = await self._select(search, *mandates, now, minutes, preserve, fresh=True)
        except CalendarUnavailable:
            await steps.sender.send_message(owner, tr("shared_meeting.calendar_error"))
            return False
        if not options:
            message = {
                "duration": tr("shared_meeting.no_duration"),
                "time": tr("shared_meeting.no_time"),
                "place": tr("shared_meeting.no_place"),
            }[command]
            await steps.sender.send_message(owner, message)
            return False
        if command == "time":
            agreement.choices = tuple(option.choice() for option in options)
            agreement.chooser = owner
            agreement.revision = trigger
        else:
            agreement.rejected_places = search.rejected_places
            self._replace_offer(agreement, options[0].choice(), trigger, owner)
        return True

    async def _minimum_duration(self, mandates: tuple[StoredMandate, StoredMandate]) -> int:
        return max([minimum_duration(await self._preferences.get(side.owner)) for side in mandates])

    async def _time_options(
        self,
        search: MeetingAgreement,
        mandates: tuple[StoredMandate, StoredMandate],
        now: datetime,
        minutes: int,
    ) -> list[SharedOption]:
        options = await self._select(
            search, *mandates, now, minutes, ("place",), count=3, fresh=True
        )
        if len(options) < 3:
            minimum = await self._minimum_duration(mandates)
            if minimum < minutes:
                search.rejected_times += tuple(
                    start
                    for option in options
                    if isinstance(start := option.offer.values.get("time"), datetime)
                )
                options.extend(
                    await self._select(
                        search,
                        *mandates,
                        now,
                        minimum,
                        ("place",),
                        count=3 - len(options),
                        fresh=True,
                    )
                )
        return options

    @staticmethod
    def _replace_offer(
        agreement: MeetingAgreement,
        choice: MeetingChoice,
        revision: int,
        *owners: int,
    ) -> None:
        if choice.offer != agreement.offer:
            agreement.previous_offer = agreement.offer
        agreement.offer = choice.offer
        agreement.duration_minutes = offer_minutes(choice.terms())
        agreement.required = tuple(sorted(set(agreement.required).union(choice.required, owners)))
        agreement.approved = ()
        agreement.revision = revision

    async def _active_mandates(
        self,
        agreement: MeetingAgreement,
    ) -> tuple[StoredMandate, StoredMandate] | None:
        left, right = await asyncio.gather(
            self._steps.mandates.active(owner_for_user(agreement.initiator)),
            self._steps.mandates.active(owner_for_user(agreement.counterpart)),
        )
        if (
            left is None
            or right is None
            or any(side.mandate.template != "meeting" for side in (left, right))
        ):
            return None
        return left, right

    async def _recover(
        self,
        agreement: MeetingAgreement,
        trigger: int,
        *,
        shorten: bool = False,
    ) -> None:
        now = self._steps.clock.now()
        if now >= agreement.deadline:
            await self._cards.expire(agreement)
            group = pair_id(agreement.initiator, agreement.counterpart)
            for pending in await self._steps.scheduler.pending(group):
                if pending.key.startswith(f"shared-meeting:{agreement.cause}:"):
                    await self._steps.scheduler.complete(pending.key)
            return
        agreement.choices, agreement.chooser = (), None
        owner_ids = (agreement.initiator, agreement.counterpart)
        mandates = await self._active_mandates(agreement)
        if mandates is None:
            agreement.recovery = "dates"
        else:
            await self._find_replacement(
                agreement, mandates, now, owner_ids, trigger, shorten=shorten
            )
        agreement.revision = -trigger
        await self._advance(agreement, transition=trigger)

    async def _find_replacement(
        self,
        agreement: MeetingAgreement,
        mandates: tuple[StoredMandate, StoredMandate],
        now: datetime,
        owners: tuple[int, int],
        trigger: int,
        *,
        shorten: bool,
    ) -> None:
        current = agreement.duration_minutes or DEFAULT_MEETING_MINUTES
        minimum = await self._minimum_duration(mandates)
        try:
            options = await self._select(
                agreement,
                *mandates,
                now,
                minimum if shorten else max(current, minimum),
                ("place",),
                fresh=True,
            )
            if options:
                agreement.left_mandate, agreement.right_mandate = (side.id for side in mandates)
                self._replace_offer(agreement, options[0].choice(), -trigger, *owners)
                agreement.recovery = None
                return
            if (
                not shorten
                and minimum < current
                and await self._select(
                    agreement,
                    *mandates,
                    now,
                    minimum,
                    ("place",),
                    fresh=True,
                )
            ):
                agreement.recovery = "duration"
                return
        except CalendarUnavailable:
            agreement.recovery = "retry"
            return
        places = [
            {
                place_key(value)
                for issue in side.mandate.issues
                if isinstance(issue, PlaceIssue) and issue.id == "place"
                for value in issue.choices
            }
            for side in mandates
        ]
        common_places = (places[0] & places[1]).difference(agreement.rejected_places)
        agreement.recovery = "dates" if common_places else "place"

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

    async def _commit(self, agreement: MeetingAgreement, job: Job) -> None:
        steps = self._steps
        left = await self._connections.get(agreement.connection)
        right = await self._connections.get(agreement.peer_connection)
        first, second = self._booking_keys(agreement)
        left_record = await steps.sessions.get(first[1])
        right_record = await steps.sessions.get(second[1])
        if left_record is not None and left_record.shared_with is None:
            return
        if (
            left_record is None
            and right_record is None
            and left is not None
            and left.can_reply
            and steps.clock.now() < agreement.deadline
            and (right is None or not await self._peer_can_reply(right, agreement.initiator))
        ):
            await self._release(agreement)
            await self._cards.finish(agreement, tr("shared_meeting.closed"), notify=False)
            await self._open_human(left, agreement, "peer_chat_unavailable_at_confirmation")
            return
        if left is None or right is None or not left.can_reply or not right.can_reply:
            record = left_record or right_record
            if record is not None:
                await self._close(record, "business_disconnected")
            await self._release(agreement)
            await self._cards.finish(agreement, tr("shared_meeting.closed"), notify=False)
            return
        offer = agreement.terms()
        if any(
            record is not None and record.closed_at is not None
            for record in (left_record, right_record)
        ):
            record = left_record or right_record
            if record is not None:
                await self._close(record, "owner_stopped")
            await self._release(agreement)
            return
        if left_record is None and right_record is None:
            if steps.clock.now() >= agreement.deadline:
                await self._release(agreement)
                await self._cards.expire(agreement)
                return
            if await self._has_active(left, right) or any(
                [
                    await self._at_limit(agreement.initiator, agreement.active_limit),
                    await self._at_limit(agreement.counterpart, agreement.peer_limit),
                ]
            ):
                await self._release(agreement)
                await self._cards.finish(agreement, tr("shared_meeting.confirmation_failed"))
                return
            if self._access is not None and not (
                await self._access.allows(agreement.initiator)
                and await self._access.allows(agreement.counterpart)
            ):
                await self._release(agreement)
                await self._cards.finish(agreement, tr("shared_meeting.closed"))
                return
            try:
                authorized = await self._still_authorized(agreement, left, right, offer)
            except CalendarUnavailable:
                authorized = False
            interval = meeting_interval(offer)
            if not (
                authorized
                and interval is not None
                and interval[0] > steps.clock.now()
                and await self._bookings.reserve_pair(first, second, interval)
            ):
                await self._release(agreement)
                trigger = job.key.rsplit(":", 1)[1]
                await self._recover(
                    agreement, int(trigger) if trigger.isdigit() else agreement.cause
                )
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
        await steps.sessions.mark_shared_agreed(first[1], second[1], steps.clock.now())
        for ctx, owner in ((first_ctx, left.owner_user_id), (second_ctx, right.owner_user_id)):
            await self._execution.confirm(ctx, message_id=agreement.cards.get(owner))
        delivered = first_ctx.find(Delivered, agreement.cause) or second_ctx.find(
            Delivered, agreement.cause
        )
        if delivered is None:

            async def send() -> int:
                title = tr("shared_meeting.title", title=agreement.title) if agreement.title else ""
                sent = await steps.sender.send_message(
                    left.owner_user_id,
                    f"{self._renderer.accept(offer)}{title}",
                    business_connection_id=right.id,
                )
                return sent.message_id

            result = await deliver(steps.delivery, f"{first[1]}:shared-confirmation", send)
            logger.info(
                "shared_meeting_confirmation_delivery",
                session_id=str(job.session),
                update_id=agreement.cause,
                outcome=result.state,
                message_id=result.message_id or None,
            )
            delivered = Delivered(cause=agreement.cause, message_id=result.message_id)
        for ctx in (first_ctx, second_ctx):
            if ctx.find(Delivered, agreement.cause) is None:
                await steps.append(ctx, delivered)

    async def _still_authorized(
        self,
        agreement: MeetingAgreement,
        left: BusinessConnection,
        right: BusinessConnection,
        offer: Offer,
    ) -> bool:
        now = self._steps.clock.now()
        view = SessionView(state=SessionState.NEGOTIATING, disclosed=True)
        for connection, counterpart, expected in (
            (left, right, agreement.left_mandate),
            (right, left, agreement.right_mandate),
        ):
            user_id = connection.owner_user_id
            current = await self._steps.mandates.active(owner_for_user(user_id))
            if current is None or current.id != expected:
                return False
            preferences = await self._preferences.get(current.owner)
            approved = user_id in agreement.approved
            if (
                preferences.get("confirm_before_agreeing")
                and not approved
                or (agreement.duration_minutes or offer_minutes(offer) or DEFAULT_MEETING_MINUTES)
                < minimum_duration(preferences)
            ):
                return False
            session = session_id_for(connection.id, counterpart.owner_user_id, agreement.cause)
            start, place = offer.values.get("time"), offer.values.get("place")
            if not isinstance(start, datetime) or not isinstance(place, str):
                return False
            label = _matching_place(place, _places(current.mandate.issues))
            if label is None:
                return False
            local_offer = _with_place(offer, label)
            compiled = await self._compile(
                current, now, agreement.duration_minutes, session, starts=(start,)
            )
            context = AuthContext(
                view,
                compiled,
                counterpart.owner_user_id,
                now,
                True,
                approved=frozenset({local_offer.hash()}) if approved else frozenset(),
            )
            if not isinstance(
                self._steps.authorizer.authorize(Action("accept_offer", local_offer), context),
                Allow,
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
        return ctx

    async def _notice(self, connection: BusinessConnection, text: str) -> None:
        try:
            await self._steps.sender.send_message(
                connection.user_chat_id,
                text,
            )
        except SendRejected:
            logger.warning("shared_meeting_owner_notice_failed")
