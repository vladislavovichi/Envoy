from dataclasses import dataclass, replace
from typing import Literal, Protocol

from aiolimiter import AsyncLimiter

from envoy.app.admin_invites import ADMIN_INVITE_ACTION, admin_invite_code
from envoy.domain.telegram import (
    BotMessageUpdate,
    BusinessConnectionUpdate,
    BusinessMessageUpdate,
    CallbackUpdate,
    GuestMessageUpdate,
    InlineQueryUpdate,
    ManagedBotUpdate,
    MessageUpdate,
    PaymentUpdate,
    PreCheckoutUpdate,
    UnsupportedUpdate,
    Update,
    WidgetQueryUpdate,
    is_stop_command,
)
from envoy.security.payment import redact_payment_details

type SenderClass = Literal[
    "owner", "personal", "counterpart", "owner_in_business_chat", "personal_in_business_chat"
]
type DropReason = Literal[
    "not_text",
    "too_long",
    "bot_sender",
    "rate_limited",
    "unknown_sender",
    "edited",
    "wrong_chat",
    "not_command",
]
PERSONAL_ACTIONS = frozenset(
    {
        "personal:home",
        "personal:setup",
        "personal:preferences",
        "personal:meetings",
        "personal:settings",
        "personal:subscription",
        "personal:pay",
        ADMIN_INVITE_ACTION,
    }
)
PERSONAL_SESSION_ACTIONS = frozenset(
    {"mandate_confirm", "mandate_cancel", "approve", "decline", "meeting", "bizchat"}
)


class OwnerDirectory(Protocol):
    async def is_owner(self, user_id: int) -> bool: ...
    async def is_connected(self, user_id: int) -> bool: ...
    async def connection_owner(self, connection_id: str) -> int | None: ...


@dataclass(frozen=True)
class Passed:
    update: Update
    sender: SenderClass
    payment_details_redacted: bool = False


@dataclass(frozen=True)
class Dropped:
    reason: DropReason


class InboundFilter:
    def __init__(self, owners: OwnerDirectory, max_text_length: int, rate_per_minute: int) -> None:
        if max_text_length <= 0 or rate_per_minute <= 0:
            raise ValueError("Limits must be positive")
        self._owners = owners
        self._max_text_length = max_text_length
        self._rate = rate_per_minute
        self._limiters: dict[int, AsyncLimiter] = {}

    async def _admit(self, user_id: int) -> bool:
        limiter = self._limiters.get(user_id)
        if limiter is None:
            limiter = self._limiters[user_id] = AsyncLimiter(self._rate, 60)
        if not limiter.has_capacity():
            return False
        await limiter.acquire()
        return True

    async def check(self, update: Update, *, defer_business_text: bool = False) -> Passed | Dropped:
        sender: SenderClass
        match update:
            case UnsupportedUpdate():
                return Dropped("not_text")
            case BusinessConnectionUpdate():
                sender = (
                    "owner"
                    if await self._owners.is_owner(update.connection.owner_user_id)
                    else "personal"
                )
                return Passed(update, sender)
            case CallbackUpdate():
                if await self._owners.is_owner(update.user_id):
                    sender = "owner"
                elif update.chat_id != update.user_id:
                    return Dropped("wrong_chat")
                elif update.data in PERSONAL_ACTIONS or (
                    update.data.partition(":")[0] in PERSONAL_SESSION_ACTIONS
                    and await self._owners.is_connected(update.user_id)
                ):
                    sender = "personal"
                else:
                    return Dropped("unknown_sender")
                if not await self._admit(update.user_id):
                    return Dropped("rate_limited")
                return Passed(update, sender)
            case WidgetQueryUpdate():
                if await self._owners.is_owner(update.user_id):
                    sender = "owner"
                elif (update.data or "").startswith(("a:", "d:", "l:")) and (
                    await self._owners.is_connected(update.user_id)
                ):
                    sender = "personal"
                else:
                    return Dropped("unknown_sender")
                if update.chat_id != update.user_id:
                    return Dropped("wrong_chat")
                if not await self._admit(update.user_id):
                    return Dropped("rate_limited")
                return Passed(update, sender)
            case ManagedBotUpdate():
                if not await self._owners.is_owner(update.user_id):
                    return Dropped("unknown_sender")
                return Passed(update, "owner")
            case GuestMessageUpdate() | InlineQueryUpdate():
                if not await self._admit(update.user_id):
                    return Dropped("rate_limited")
                return Passed(update, "counterpart")
            case MessageUpdate():
                if await self._owners.is_owner(update.user_id):
                    return await self.filter_text(update, "owner")
                return await self._personal_message(update)
            case BotMessageUpdate() | PreCheckoutUpdate() | PaymentUpdate():
                return Passed(update, "counterpart")
            case BusinessMessageUpdate():
                owner = await self._owners.connection_owner(update.connection_id)
                if owner is None:
                    return Dropped("unknown_sender")
                sender = "counterpart"
                if update.user_id == owner:
                    sender = (
                        "owner_in_business_chat"
                        if await self._owners.is_owner(owner)
                        else "personal_in_business_chat"
                    )
                if sender != "counterpart" and is_stop_command(update):
                    return Passed(update, sender)
                if update.done_task_ids and not update.edited:
                    return Passed(update, sender)
                return await self.filter_text(
                    update, sender, defer_business_text=defer_business_text
                )

    async def _personal_message(self, update: MessageUpdate) -> Passed | Dropped:
        if update.chat_id != update.user_id:
            return Dropped("wrong_chat")
        parts = (update.text or "").split()
        command = parts[0] if parts else ""
        if command in ("/menu", "/draft") and len(parts) == 1:
            return await self.filter_text(update, "personal")
        if command == "/start" and (
            len(parts) == 1
            or (
                len(parts) == 2
                and parts[1].startswith("bizChat")
                and parts[1][7:].lstrip("-").isdigit()
            )
        ):
            return await self.filter_text(update, "personal")
        if len(parts) == 2 and command in ("/start", "/authorize"):
            return await self.filter_text(update, "counterpart")
        if (
            not command.startswith("/") or command in ("/cancel", "/meeting")
        ) and await self._owners.is_connected(update.user_id):
            return await self.filter_text(update, "personal")
        return Dropped("unknown_sender")

    async def filter_text(
        self,
        update: MessageUpdate | BusinessMessageUpdate,
        sender: SenderClass,
        *,
        defer_business_text: bool = False,
    ) -> Passed | Dropped:
        if update.edited:
            return Dropped("edited")
        if update.is_bot:
            return Dropped("bot_sender")
        if update.content_kind != "text" or update.text is None:
            return Dropped("not_text")
        if defer_business_text:
            if sender == "counterpart":
                # Wait for the chat lock and an active session before inspecting the text.
                return Passed(update, sender)
            command = update.text.split(maxsplit=1)
            if not command or command[0].lower() not in {"/envoy", "/stop", "/invite"}:
                return Dropped("not_command")
        if len(update.text) > self._max_text_length:
            return Dropped("too_long")
        if not await self._admit(update.user_id):
            return Dropped("rate_limited")
        if (
            isinstance(update, MessageUpdate)
            and update.chat_id == update.user_id
            and admin_invite_code(update.text) is not None
        ):
            return Passed(replace(update, entities=()), sender)
        text, redacted = redact_payment_details(update.text, update.entities)
        return Passed(replace(update, text=text, entities=()), sender, redacted)
