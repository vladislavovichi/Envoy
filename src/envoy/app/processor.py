from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID

import structlog

from envoy.app.admin_invites import ADMIN_INVITE_ACTION, admin_invite_code
from envoy.app.agent_flow import CALLBACK_PREFIX, AgentFlow
from envoy.app.dialogs import DialogAdmission, DialogMachine, DialogStopped, MemoryDialogState
from envoy.app.dispute_flow import DisputeFlow
from envoy.app.execution_flow import MEETING_CARD_PREFIX, ExecutionFlow
from envoy.app.invitations import AGENT_PREFIX, InvitationFlow
from envoy.app.locks import SessionLocks, session_key
from envoy.app.managed_bot_flow import ManagedBotFlow
from envoy.app.mandate_widget import MandateWidgetFlow
from envoy.app.owner_flow import OwnerFlow
from envoy.app.payment_updates import PaymentUpdates
from envoy.app.personal_plan import PersonalAccess, PersonalPlans
from envoy.app.ports import (
    BusinessConnectionRepository,
    Job,
    SessionRecord,
    SessionRepository,
    UpdateLedger,
)
from envoy.app.session_flow import SessionFlow
from envoy.app.shared_meeting import SharedMeetingFlow, pair_id
from envoy.app.shared_meeting_review import MeetingRequest
from envoy.app.widget_queries import WidgetQueryFlow
from envoy.app.window import ReplyWindow
from envoy.domain.ids import OwnerId, SessionId, owner_for_user
from envoy.domain.telegram import (
    BotMessageUpdate,
    BusinessConnection,
    BusinessConnectionUpdate,
    BusinessMessageUpdate,
    CallbackUpdate,
    GuestMessageUpdate,
    InlineButton,
    InlineQueryUpdate,
    ManagedBotUpdate,
    MessageUpdate,
    PaymentUpdate,
    PreCheckoutUpdate,
    Update,
    WidgetQueryUpdate,
    is_stop_command,
)
from envoy.locale import tr
from envoy.observability.metrics import UPDATE_DROPS, observe
from envoy.security.inbound import PERSONAL_ACTIONS, Dropped, InboundFilter, SenderClass

__all__ = ["SessionLocks", "UpdateProcessor"]

logger = structlog.get_logger()


type ConnectionLookup = Callable[[str], Awaitable[BusinessConnection | None]]


class ConfiguredOwnerDirectory:
    def __init__(
        self,
        owner_ids: frozenset[int],
        connections: BusinessConnectionRepository,
        access: PersonalAccess | None = None,
        lookup: ConnectionLookup | None = None,
    ) -> None:
        self._lookup = lookup
        self._owner_ids = owner_ids
        self._connections = connections
        self._access = access

    async def is_owner(self, user_id: int) -> bool:
        if self._access is not None:
            return await self._access.is_admin(user_id)
        return user_id in self._owner_ids

    async def is_connected(self, user_id: int) -> bool:
        return await self._connections.has_enabled(user_id)

    async def connection_owner(self, connection_id: str) -> int | None:
        connection = await self._connections.get(connection_id)
        if connection is None and self._lookup is not None:
            fetched = await self._lookup(connection_id)
            if fetched is not None and fetched.id == connection_id and fetched.enabled:
                await self._connections.insert_if_missing(fetched)
                connection = await self._connections.get(connection_id)
                if connection is not None and connection.enabled:
                    logger.info("business_connection_recovered")
        if connection is None or not connection.enabled:
            return None
        return connection.owner_user_id


def _valid_business_peer(peer: str) -> bool:
    return len(peer) <= 16 and peer.isascii() and peer.isdigit() and 0 < int(peer) < 2**52


class UpdateProcessor:
    def __init__(
        self,
        ledger: UpdateLedger,
        inbound: InboundFilter,
        session_flow: SessionFlow,
        owner_flow: OwnerFlow,
        execution: ExecutionFlow,
        connections: BusinessConnectionRepository,
        sessions: SessionRepository,
        window: ReplyWindow,
        locks: SessionLocks,
        widgets: WidgetQueryFlow | None = None,
        agents: AgentFlow | None = None,
        invitations: InvitationFlow | None = None,
        mandate_widget: MandateWidgetFlow | None = None,
        managed: ManagedBotFlow | None = None,
        *,
        personal_plans: PersonalPlans,
        access: PersonalAccess | None = None,
        calendar_url: str | None = None,
        admin_url: str | None = None,
        dialogs: DialogMachine | None = None,
        shared_meetings: SharedMeetingFlow | None = None,
    ) -> None:
        self._ledger = ledger
        self._inbound = inbound
        self._sessions_flow = session_flow
        self._owner_flow = owner_flow
        self._execution = execution
        self._connections = connections
        self._sessions = sessions
        self._window = window
        self._locks = locks
        self._dialogs = dialogs or DialogMachine(MemoryDialogState())
        self._widgets = widgets
        self._agents = agents
        self._invitations = invitations
        self._mandate_widget = mandate_widget
        self._personal_plans = personal_plans
        self._access = access
        self._shared_meetings = shared_meetings
        self._calendar_url = calendar_url
        self._admin_url = admin_url
        self.managed = managed
        self.payments: PaymentUpdates | None = None
        self.disputes: DisputeFlow | None = None

    async def _payment(self, update: Update) -> bool:
        match update:
            case PreCheckoutUpdate():
                if self.payments is not None:
                    await self.payments.on_pre_checkout(update)
                return True
            case PaymentUpdate():
                if self.payments is not None:
                    await self.payments.on_payment(update)
                return True
            case MessageUpdate() if self.payments is not None:
                return await self.payments.on_command(update)
            case _:
                return False

    async def _dispute(self, update: Update) -> bool:
        if self.disputes is None:
            return False
        match update:
            case CallbackUpdate():
                return await self.disputes.on_callback(update)
            case MessageUpdate():
                return await self.disputes.on_message(update)
            case _:
                return False

    async def is_priority_stop(self, update: Update) -> bool:
        if not isinstance(update, BusinessMessageUpdate) or not is_stop_command(update):
            return False
        connection = await self._connections.get(update.connection_id)
        return (
            connection is not None
            and connection.enabled
            and connection.owner_user_id == update.user_id
        )

    def admission(self, update: Update) -> DialogAdmission | None:
        if isinstance(update, BusinessMessageUpdate):
            return self._dialogs.admission((update.connection_id, update.chat_id))
        return None

    def cancel_admissions(self, update: BusinessMessageUpdate) -> None:
        self._dialogs.cancel_admissions((update.connection_id, update.chat_id))

    async def process(self, update: Update, admission: DialogAdmission | None = None) -> str:
        with observe("telegram_update", update.kind) as result:
            result.outcome = await self._process(update, admission or self.admission(update))
            return result.outcome

    @staticmethod
    def _log_drop(update: Update, result: Dropped) -> None:
        UPDATE_DROPS.labels(update.kind, result.reason).inc()
        logger.info(
            "update_dropped",
            update_id=update.update_id,
            update_kind=update.kind,
            reason=result.reason,
        )

    async def _process(self, update: Update, admission: DialogAdmission | None) -> str:
        if await self._payment(update) or await self._dispute(update):
            return "handled"
        if isinstance(update, BotMessageUpdate):
            if self._agents is not None:
                logger.info("update_dispatched", step="agent_protocol")
                await self._agents.receive(update)
                return "handled"
            logger.info("update_dropped", reason="agent_protocol_disabled")
            return "dropped"
        if await self._ledger.begin(update.update_id) == "done":
            return "duplicate"
        result = await self._inbound.check(update, defer_business_text=True)
        if isinstance(result, Dropped):
            self._log_drop(update, result)
            if isinstance(update, WidgetQueryUpdate) and self._widgets is not None:
                await self._widgets.reject(update)
            await self._ledger.complete(update.update_id)
            return "dropped"
        allowed = await self._subscription_gate(result.update, result.sender)
        if allowed:
            logger.info("update_dispatched", sender_class=result.sender)
            try:
                await self._dispatch(result.update, result.sender, admission)
            except DialogStopped:
                await self._ledger.complete(update.update_id)
                return "cancelled"
        await self._ledger.complete(update.update_id)
        return "handled" if allowed else "subscription_required"

    async def _subscription_gate(self, update: Update, sender: SenderClass) -> bool:
        if self._access is None or sender in ("owner", "owner_in_business_chat"):
            return True
        match update:
            case MessageUpdate() if self._owner_flow.miniapp_url is not None:
                return True
            case CallbackUpdate() if update.data in PERSONAL_ACTIONS or update.data.startswith(
                ("meeting:cancel:", "bizchat:stop:")
            ):
                return True
            case MessageUpdate() if sender == "personal":
                if (update.text or "").split(maxsplit=1)[:1] in (["/start"], ["/menu"]):
                    return True
            case MessageUpdate() if sender == "counterpart":
                if (update.text or "").split(maxsplit=1)[:1] == ["/start"]:
                    return True
            case WidgetQueryUpdate():
                if await self._access.allows(update.user_id):
                    return True
                if self._widgets is not None:
                    await self._widgets.reject(update)
                await self._personal_home(update.user_id, action="personal:subscription")
                return False
            case CallbackUpdate():
                if await self._access.allows(update.user_id):
                    return True
                await self._personal_home(update.user_id, update)
                return False
            case BusinessMessageUpdate() if sender == "personal_in_business_chat":
                command = (update.text or "").lower().split(maxsplit=1)[:1]
                if is_stop_command(update):
                    return True
                if await self._access.allows(update.user_id):
                    return True
                if command == ["/envoy"]:
                    await self._personal_home(update.user_id, action="personal:subscription")
                return False
            case BusinessMessageUpdate():
                owner = await self._connections.get(update.connection_id)
                return owner is not None and await self._access.allows(owner.owner_user_id)
            case GuestMessageUpdate() | InlineQueryUpdate():
                return await self._access.allows(update.user_id)
            case _:
                return True
        if await self._access.allows(update.user_id):
            return True
        await self._personal_home(update.user_id, action="personal:subscription")
        return False

    async def _dispatch(
        self, update: Update, sender: SenderClass, admission: DialogAdmission | None
    ) -> None:
        if (
            self._access is not None
            and isinstance(update, MessageUpdate)
            and update.chat_id == update.user_id
            and not update.is_bot
            and (
                (update.text or "").split(maxsplit=1)[:1] == ["/start"]
                or (
                    self._owner_flow.miniapp_url is None
                    and (update.text or "").split(maxsplit=1)[:1] == ["/menu"]
                )
            )
        ):
            await self._access.admin_invites.remember(
                update.user_id, update.sender_name, update.username
            )
        match update:
            case MessageUpdate() if (
                update.chat_id == update.user_id
                and len(parts := (update.text or "").split()) == 2
                and parts[0] == "/start"
                and parts[1].startswith(MEETING_CARD_PREFIX)
            ):
                await self._execution.open_counterpart_card(
                    update.user_id, parts[1].removeprefix(MEETING_CARD_PREFIX)
                )
            case MessageUpdate() if (
                self._shared_meetings is not None
                and update.chat_id == update.user_id
                and (update.text or "").split(maxsplit=1)[:1] == ["/meeting"]
            ):
                await self._review_meeting(
                    self._shared_meetings,
                    update.user_id,
                    update.update_id,
                    (update.text or "").split(maxsplit=4),
                )
            case CallbackUpdate() if (
                self._shared_meetings is not None
                and update.chat_id == update.user_id
                and update.data.startswith("meeting:")
            ):
                if update.data.startswith("meeting:cancel:"):
                    await self._shared_meetings.answer_callback(update.callback_id)
                    await self._cancel_meeting(
                        update.user_id, update.data.removeprefix("meeting:cancel:")
                    )
                else:
                    await self._review_meeting(
                        self._shared_meetings,
                        update.user_id,
                        update.update_id,
                        update.data.split(":"),
                        callback_id=update.callback_id,
                        message_id=update.message_id,
                    )
            case MessageUpdate() if (
                self._shared_meetings is not None
                and update.chat_id == update.user_id
                and await self._meeting_input(self._shared_meetings, update)
            ):
                return
            case MessageUpdate() if (
                self._access is not None
                and update.chat_id == update.user_id
                and (code := admin_invite_code(update.text or "")) is not None
            ):
                accepted = await self._access.redeem_admin_invite(
                    update.user_id, code, update.username
                )
                await self._owner_flow.on_admin_invite_redeemed(
                    update.user_id, accepted, member=code.startswith("userTo_")
                )
            case MessageUpdate() if (
                update.chat_id == update.user_id
                and len(parts := (update.text or "").split()) == 2
                and parts[0] == "/start"
                and parts[1].startswith("bizChat")
                and _valid_business_peer(peer := parts[1][7:])
            ):
                await self._business_chat_panel(update.user_id, int(peer), sender)
            case CallbackUpdate() if update.chat_id == update.user_id and update.data.startswith(
                "bizchat:"
            ):
                await self._owner_flow.acknowledge_business_chat(update)
                parts = update.data.split(":")
                if len(parts) == 4 and _valid_business_peer(parts[2]):
                    await self._business_chat_panel(
                        update.user_id, int(parts[2]), sender, update, parts[1], parts[3]
                    )
            case MessageUpdate() if self._owner_flow.miniapp_url is not None:
                await self._miniapp_start(update)
            case BusinessConnectionUpdate():
                await self._connections.upsert(update.connection)
                if not update.connection.enabled:
                    owner = owner_for_user(update.connection.owner_user_id)
                    for session in await self._sessions.list_active(owner):
                        if session.connection_id == update.connection.id:
                            async with self._dialogs.work(session_key(session)):
                                if (
                                    session.shared_with is not None
                                    and self._shared_meetings is not None
                                ):
                                    group = pair_id(
                                        update.connection.owner_user_id, session.counterpart_chat_id
                                    )
                                    async with self._dialogs.work(("shared-meeting", group.int)):
                                        await self._shared_meetings.disconnect(
                                            session, update.connection.owner_user_id
                                        )
                                elif sender == "personal":
                                    await self._sessions_flow.close_disconnected(session)
            case ManagedBotUpdate():
                if self.managed is not None:
                    await self.managed.reconcile(update)
            case GuestMessageUpdate():
                if self._invitations is not None:
                    await self._invitations.on_guest(update)
            case InlineQueryUpdate():
                if self._invitations is not None:
                    await self._invitations.on_inline(update)
            case MessageUpdate() if sender == "counterpart":
                if self._invitations is not None:
                    await self._invitations.on_private(update)
            case MessageUpdate() if sender == "personal":
                text = (update.text or "").strip()
                parts = text.split(maxsplit=1)
                command = parts[0] if parts else ""
                if command in ("/start", "/menu"):
                    await self._personal_home(update.user_id)
                elif command == "/draft" and self._mandate_widget is not None:
                    await self._mandate_widget.send_editor(update.user_id)
                else:
                    await self._draft(update, text)
            case MessageUpdate():
                text = (update.text or "").strip()
                parts = text.split(maxsplit=1)
                command = parts[0] if parts else ""
                argument = parts[1] if len(parts) == 2 else ""
                personal_chat = self._access is not None and update.chat_id == update.user_id
                if command == "/start":
                    if personal_chat:
                        if not argument or (
                            argument.startswith("bizChat") and argument[7:].lstrip("-").isdigit()
                        ):
                            await self._personal_home(update.user_id)
                        elif self._invitations is not None:
                            await self._invitations.on_private(update)
                    else:
                        await self._owner_flow.on_start(update.chat_id)
                elif command == "/authorize" and personal_chat and self._invitations is not None:
                    await self._invitations.on_private(update)
                elif command == "/menu":
                    if update.chat_id == update.user_id:
                        await self._personal_home(update.user_id)
                elif command == "/agent" and self._agents is not None:
                    await self._agents.on_command(update)
                elif command == "/draft" and self._mandate_widget is not None:
                    if personal_chat:
                        await self._mandate_widget.send_editor(update.user_id)
                    else:
                        await self._mandate_widget.send(update.user_id)
                elif command == "/mybot" and self.managed is not None:
                    await self.managed.request(update.user_id)
                else:
                    await self._draft(update, text)
            case CallbackUpdate():
                if (
                    self._owner_flow.miniapp_url is not None
                    and update.chat_id == update.user_id
                    and (update.data in PERSONAL_ACTIONS or update.data.startswith("mandate_"))
                ):
                    await self._owner_flow.on_start(update.user_id, update)
                elif update.data in PERSONAL_ACTIONS and update.chat_id == update.user_id:
                    async with self._locks.for_key(("personal-cabinet", update.user_id)):
                        await self._personal_home(update.user_id, update)
                elif update.data.startswith(CALLBACK_PREFIX) and self._agents is not None:
                    await self._agents.on_callback(update)
                elif update.data.startswith("mandate_"):
                    await self._owner_flow.on_callback(owner_for_user(update.user_id), update)
                else:
                    record = await self._sessions_flow.callback_session(update)
                    if record is None:
                        await self._sessions_flow.on_callback(update)
                    else:
                        async with self._dialogs.work(session_key(record)):
                            await self._sessions_flow.on_callback(update)
            case BusinessMessageUpdate():
                await self._business(update, sender, admission)
            case WidgetQueryUpdate():
                if self._widgets is not None:
                    await self._widgets.handle(update)

    async def _cancel_meeting(self, user_id: int, identity: str) -> None:
        try:
            session = SessionId(UUID(hex=identity))
        except ValueError:
            return
        await self.cancel_meeting(owner_for_user(user_id), session)

    @asynccontextmanager
    async def _meeting_work(self, record: SessionRecord) -> AsyncGenerator[None]:
        async with self._dialogs.work(session_key(record)):
            peer = (
                None if record.shared_with is None else await self._sessions.get(record.shared_with)
            )
            if peer is None:
                yield
            else:
                group = pair_id(peer.counterpart_chat_id, record.counterpart_chat_id)
                async with self._dialogs.work(("shared-meeting", group.int)):
                    yield

    async def cancel_meeting(self, owner: OwnerId, session: SessionId) -> bool:
        record = await self._sessions.get(session)
        if record is None or record.owner_id != owner:
            return False
        try:
            async with self._meeting_work(record):
                canceled = await self._execution.cancel(record)
                if canceled and record.shared_with is None:
                    await self._sessions_flow.present(record)
                return canceled
        except DialogStopped:
            return False

    async def set_meeting_reminder(
        self, owner: OwnerId, session: SessionId, enabled: bool
    ) -> dict[str, str | None] | None:
        record = await self._sessions.get(session)
        if record is None or record.owner_id != owner:
            return None
        try:
            async with self._meeting_work(record):
                return await self._execution.set_reminder(record, enabled)
        except DialogStopped:
            return None

    async def _review_meeting(
        self,
        meetings: SharedMeetingFlow,
        owner: int,
        trigger: int,
        parts: list[str],
        *,
        callback_id: str | None = None,
        message_id: int | None = None,
    ) -> None:
        try:
            if len(parts) not in (4, 5) or len(parts[1]) > 16 or len(parts[2]) > 20:
                raise ValueError
            peer, revision = int(parts[1]), int(parts[2])
            if peer <= 0 or peer == owner or str(peer) != parts[1] or str(revision) != parts[2]:
                raise ValueError
        except ValueError:
            if callback_id is not None:
                await meetings.answer_callback(callback_id)
            return
        async with (
            self._dialogs.work(("meeting-input", owner)),
            self._dialogs.work(("shared-meeting", pair_id(owner, peer).int)),
        ):
            await meetings.review(
                owner,
                peer,
                revision,
                parts[3],
                parts[4] if len(parts) == 5 else "",
                trigger,
                callback_id=callback_id,
                message_id=message_id,
            )

    async def _meeting_input(self, meetings: SharedMeetingFlow, update: MessageUpdate) -> bool:
        text = (update.text or "").strip()
        if text.startswith("/") and text != "/cancel":
            return False
        owner = update.user_id
        async with self._dialogs.work(("meeting-input", owner)):
            state = await meetings.inputs.get_input(owner)
            if state is None:
                return False
            if text == "/cancel":
                await meetings.inputs.clear_input(owner)
                return True
            async with self._dialogs.work(("shared-meeting", pair_id(owner, state.peer).int)):
                finished = await meetings.review(
                    owner, state.peer, state.revision, state.field, text, update.update_id
                )
                if finished:
                    await meetings.inputs.clear_input(owner)
            return True

    async def _draft(self, update: MessageUpdate, text: str) -> None:
        async with self._locks.for_key(("owner-draft", update.chat_id)):
            await self._owner_flow.on_text(owner_for_user(update.user_id), update.chat_id, text)

    async def _miniapp_start(self, update: MessageUpdate) -> None:
        if update.chat_id != update.user_id:
            return
        parts = (update.text or "").split()
        if not parts:
            return
        command = parts[0]
        argument = parts[1] if len(parts) == 2 else ""
        if command == "/start" and (
            not argument or (argument.startswith("bizChat") and argument[7:].lstrip("-").isdigit())
        ):
            await self._owner_flow.on_start(update.user_id)
        elif argument and command in ("/start", "/authorize") and self._invitations is not None:
            await self._invitations.on_private(update)

    async def _personal_home(
        self, user_id: int, callback: CallbackUpdate | None = None, *, action: str | None = None
    ) -> None:
        if self._owner_flow.miniapp_url is not None:
            if callback is None and action == "personal:subscription":
                await self._owner_flow.on_subscription_required(user_id)
            else:
                await self._owner_flow.on_start(user_id, callback)
            return
        connected = await self._connections.has_enabled(user_id)
        can_reply = connected and await self._connections.has_enabled(user_id, require_reply=True)
        plan = await self._personal_plans.for_user(user_id)
        access = self._access
        administrator = access is not None and await access.is_admin(user_id)
        subscription = None
        subscribed = True
        paid = False
        admin_invite = None
        if (
            access is not None
            and administrator
            and callback is not None
            and callback.data == ADMIN_INVITE_ACTION
        ):
            admin_invite = await access.issue_admin_invite(user_id)
        if (
            access is not None
            and not administrator
            and not await access.admin_invites.has_app_access(user_id)
        ):
            now = access.clock.now()
            subscription = await access.subscriptions.get(user_id)
            if (
                callback is not None
                and callback.data == "personal:pay"
                and not subscription.active(now)
            ):
                subscription = await access.subscriptions.pay(user_id, now)
                paid = True
            subscribed = subscription.active(now)
        await self._owner_flow.on_personal_start(
            user_id,
            plan,
            callback,
            connected=connected,
            can_reply=can_reply,
            subscription=subscription,
            administrator=administrator,
            subscribed=subscribed,
            paid=paid,
            action=action,
            calendar_url=self._calendar_url,
            admin_url=self._admin_url,
            admin_invite=admin_invite,
        )

    async def _business_chat_state(
        self, connection: BusinessConnection, chat_id: int
    ) -> tuple[str, str | None]:
        record = await self._sessions.find_active(connection.id, chat_id)
        if record is not None:
            if record.agreed_at is not None:
                return tr("business_chat.agreed"), None
            return tr("business_chat.negotiating"), record.id.hex
        if self._shared_meetings is not None:
            cause = await self._shared_meetings.pending_cause(connection.owner_user_id, chat_id)
            if cause is not None:
                return tr("business_chat.negotiating"), f"p{cause}"
        if await self._window.is_open(connection.id, chat_id):
            return tr("business_chat.ready"), ""
        return tr("business_chat.message_needed"), None

    async def _business_chat_panel(
        self,
        user_id: int,
        chat_id: int,
        sender: SenderClass,
        callback: CallbackUpdate | None = None,
        action: str = "",
        target: str = "",
    ) -> None:
        connection = await self._connections.recent_chat(
            user_id, chat_id, datetime.min.replace(tzinfo=UTC)
        )
        title = tr("business_chat.title")
        button = None
        if connection is None or chat_id == user_id:
            status = tr("business_chat.unavailable")
        else:
            username = await self._connections.chat_username(connection.id, chat_id)
            if username:
                title = f"{title} · @{username}"
            if callback is not None:
                await self._business_chat_action(
                    connection, chat_id, sender, callback, action, target
                )
            status, state = await self._business_chat_state(connection, chat_id)
            if state == "":
                button = InlineButton(
                    tr("business_chat.start"), f"bizchat:start:{chat_id}:", "primary"
                )
            elif state is not None:
                button = InlineButton(
                    tr("business_chat.stop"), f"bizchat:stop:{chat_id}:{state}", "danger"
                )
        await self._owner_flow.show_business_chat(user_id, title, status, button, callback)

    async def _business_chat_action(
        self,
        connection: BusinessConnection,
        chat_id: int,
        sender: SenderClass,
        callback: CallbackUpdate,
        action: str,
        target: str,
    ) -> None:
        user_id = callback.user_id
        key = (connection.id, chat_id)
        if action == "start":
            async with self._dialogs.work(key):
                _, state = await self._business_chat_state(connection, chat_id)
                if state == "" and await self._connections.get(connection.id) == connection:
                    await self._start_meeting(
                        BusinessMessageUpdate(
                            callback.update_id,
                            connection.id,
                            chat_id,
                            user_id,
                            text="/envoy",
                            chat_username=await self._connections.chat_username(
                                connection.id, chat_id
                            ),
                        ),
                        sender != "owner",
                    )
        elif action == "stop" and target:
            _, state = await self._business_chat_state(connection, chat_id)
            if state != target:
                return
            group = ("shared-meeting", pair_id(user_id, chat_id).int)
            async with self._dialogs.stop(key), self._dialogs.stop(group):
                _, state = await self._business_chat_state(connection, chat_id)
                if state == target:
                    update = BusinessMessageUpdate(
                        callback.update_id, connection.id, chat_id, user_id, text="/stop"
                    )
                    if self._shared_meetings is None or not await self._shared_meetings.stop(
                        update
                    ):
                        await self._sessions_flow.on_owner_command(update)

    async def _business(
        self, update: BusinessMessageUpdate, sender: SenderClass, admission: DialogAdmission | None
    ) -> None:
        key = (update.connection_id, update.chat_id)
        if sender in ("owner_in_business_chat", "personal_in_business_chat") and is_stop_command(
            update
        ):
            logger.info("business_message_routed", step="stop_meeting")
            async with self._dialogs.stop(key):
                group = pair_id(update.user_id, update.chat_id)
                async with self._dialogs.stop(("shared-meeting", group.int)):
                    if self._shared_meetings is None or not await self._shared_meetings.stop(
                        update
                    ):
                        await self._sessions_flow.on_owner_command(update)
            return
        async with self._dialogs.work(key, admission):
            if sender == "counterpart":
                await self._window.record_incoming(
                    update.connection_id,
                    update.chat_id,
                    username=update.chat_username,
                    first_name=update.chat_first_name,
                )
                if (update.text or "").lower().split(maxsplit=1)[:1] == ["/envoy"]:
                    logger.info("business_message_routed", step="refresh_peer_reply_window")
                    return
            if (
                sender in ("owner_in_business_chat", "personal_in_business_chat")
                and not update.done_task_ids
                and (update.text or "").strip() == "/invite"
                and self._invitations is not None
            ):
                active = await self._sessions.find_active(update.connection_id, update.chat_id)
                if active is not None and active.shared_with is None and active.agreed_at is None:
                    await self._invitations.invite(active)
                return
            if (
                sender in ("owner_in_business_chat", "personal_in_business_chat")
                and not update.done_task_ids
            ):
                if (update.text or "").lower().split(maxsplit=1)[:1] == ["/envoy"]:
                    await self._start_meeting(update, sender == "personal_in_business_chat")
                return
            record = await self._sessions.find_active(update.connection_id, update.chat_id)
            if record is None:
                logger.info(
                    "business_message_routed", outcome="ignored", reason="no_active_session"
                )
                return
            if record.shared_with is not None:
                logger.info(
                    "business_message_routed",
                    outcome="ignored",
                    reason="shared_session",
                    session_id=str(record.id),
                )
                return
            if self._invitations is not None:
                route = await self._invitations.repo.route(record.id)
                if route is not None and route.startswith(AGENT_PREFIX):
                    logger.info(
                        "business_message_routed",
                        outcome="ignored",
                        reason="agent_protocol_session",
                        session_id=str(record.id),
                    )
                    return
            if update.done_task_ids:
                logger.info("business_message_routed", step="checklist", session_id=str(record.id))
                await self._execution.on_tasks_done(record, update)
                await self._sessions_flow.present(record)
            elif record.agreed_at is not None:
                logger.info(
                    "business_message_routed", step="flush_delivery", session_id=str(record.id)
                )
                await self._sessions_flow.flush_undelivered(record)
            else:
                checked = await self._inbound.filter_text(update, sender)
                if isinstance(checked, Dropped):
                    self._log_drop(update, checked)
                    return
                assert isinstance(checked.update, BusinessMessageUpdate)
                logger.info(
                    "business_message_routed",
                    step="interpret_reply",
                    route="bot_human",
                    session_id=str(record.id),
                )
                await self._sessions_flow.on_counterpart(record, checked.update)

    async def _start_meeting(self, update: BusinessMessageUpdate, limited: bool) -> None:
        await self._connections.touch_chat(
            update.connection_id,
            update.chat_id,
            None,
            username=update.chat_username,
            first_name=update.chat_first_name,
        )
        async with self._locks.for_key(("personal-meetings", update.user_id)):
            limit = (
                (await self._personal_plans.for_user(update.user_id)).active_meetings
                if limited
                else None
            )
            if self._shared_meetings is not None:
                async with self._dialogs.work(
                    ("shared-meeting", pair_id(update.user_id, update.chat_id).int)
                ):
                    if await self._shared_meetings.defer(update, limit):
                        return
            logger.info("meeting_route_selected", route="bot_human", reason="no_eligible_peer")
            await self._sessions_flow.on_owner_command(update, active_limit=limit)

    async def resume(self, record: SessionRecord) -> None:
        try:
            async with self._dialogs.work(session_key(record)):
                if record.shared_with is not None:
                    if record.agreed_at is not None:
                        await self._sessions_flow.ensure_jobs(record)
                    return
                await self._sessions_flow.ensure_jobs(record)
                if self._access is not None:
                    connection = await self._connections.get(record.connection_id)
                    if connection is not None and not await self._access.allows(
                        connection.owner_user_id
                    ):
                        return
                await self._sessions_flow.flush_undelivered(record)
                await self._sessions_flow.present(record)
        except DialogStopped:
            return

    async def run_job(self, job: Job) -> None:
        if job.kind == "shared_meeting" and self._shared_meetings is not None:
            request = MeetingRequest.model_validate(dict(job.payload))
            try:
                async with self._dialogs.work((request.connection, request.counterpart)):
                    first, second = sorted((request.initiator, request.counterpart))
                    async with (
                        self._locks.for_key(("personal-meetings", first)),
                        self._locks.for_key(("personal-meetings", second)),
                        self._dialogs.work(("shared-meeting", job.session.int)),
                    ):
                        await self._shared_meetings.run(job)
            except DialogStopped:
                return
            return
        record = await self._sessions.get(job.session)
        if record is None:
            await self._sessions_flow.on_job(job)
            return
        try:
            async with self._meeting_work(record):
                await self._sessions_flow.on_job(job)
        except DialogStopped:
            return
