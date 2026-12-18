from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import ClassVar, Literal

type ButtonStyle = Literal["primary", "success", "danger"]
type ContentKind = Literal["text", "service", "other"]


@dataclass(frozen=True)
class InlineButton:
    text: str
    data: str = ""
    style: ButtonStyle | None = None
    web_app_url: str | None = None
    url: str | None = None


@dataclass(frozen=True)
class ReplyMarkup:
    buttons: tuple[tuple[tuple[str, str] | InlineButton, ...], ...]
    rich: bool = False
    allow_fallback: bool = True


@dataclass(frozen=True)
class SentMessage:
    message_id: int
    chat_id: int
    text: str


@dataclass(frozen=True)
class TextEntity:
    type: str
    offset: int
    length: int


@dataclass(frozen=True)
class BusinessConnection:
    id: str
    owner_user_id: int
    user_chat_id: int
    rights: Mapping[str, bool] = field(default_factory=lambda: MappingProxyType({}))
    enabled: bool = True

    @property
    def can_reply(self) -> bool:
        return self.enabled and self.rights.get("can_reply", True)


@dataclass(frozen=True)
class MessageUpdate:
    kind: ClassVar[str] = "message"
    update_id: int
    chat_id: int
    user_id: int
    is_bot: bool = False
    message_id: int = 0
    text: str | None = None
    entities: tuple[TextEntity, ...] = ()
    content_kind: ContentKind = "text"
    edited: bool = False
    sender_name: str | None = None
    username: str | None = None


@dataclass(frozen=True)
class BusinessConnectionUpdate:
    kind: ClassVar[str] = "business_connection"
    update_id: int
    connection: BusinessConnection


@dataclass(frozen=True)
class BusinessMessageUpdate:
    kind: ClassVar[str] = "business_message"
    update_id: int
    connection_id: str
    chat_id: int
    user_id: int
    is_bot: bool = False
    message_id: int = 0
    text: str | None = None
    entities: tuple[TextEntity, ...] = ()
    content_kind: ContentKind = "text"
    edited: bool = False
    done_task_ids: tuple[int, ...] = ()
    chat_username: str | None = None
    chat_first_name: str | None = None


@dataclass(frozen=True)
class CallbackUpdate:
    kind: ClassVar[str] = "callback"
    update_id: int
    callback_id: str
    user_id: int
    chat_id: int | None
    message_id: int | None
    data: str


@dataclass(frozen=True)
class WidgetQueryUpdate:
    kind: ClassVar[str] = "widget_query"
    update_id: int
    query_id: str
    user_id: int
    chat_id: int | None
    message_id: int | None
    data: str | None
    received_at: datetime


@dataclass(frozen=True)
class BotMessageUpdate:
    kind: ClassVar[str] = "bot_message"
    bot_id: int
    update_id: int
    from_bot_id: int
    chat_id: int
    text: str
    received_at: datetime
    from_username: str | None = None


@dataclass(frozen=True)
class GuestMessageUpdate:
    kind: ClassVar[str] = "guest_message"
    update_id: int
    guest_query_id: str
    user_id: int
    chat_id: int
    text: str | None


@dataclass(frozen=True)
class InlineQueryUpdate:
    kind: ClassVar[str] = "inline_query"
    update_id: int
    query_id: str
    user_id: int
    query: str


@dataclass(frozen=True)
class ManagedBotUpdate:
    kind: ClassVar[str] = "managed_bot"
    update_id: int
    user_id: int
    bot_id: int
    bot_username: str


@dataclass(frozen=True)
class PreCheckoutUpdate:
    kind: ClassVar[str] = "pre_checkout"
    update_id: int
    query_id: str
    user_id: int
    currency: str
    amount: int
    payload: str


@dataclass(frozen=True)
class PaymentUpdate:
    kind: ClassVar[str] = "payment"
    update_id: int
    user_id: int
    chat_id: int
    payload: str
    telegram_charge_id: str
    amount: int
    refunded: bool
    received_at: datetime


@dataclass(frozen=True)
class UnsupportedUpdate:
    kind: ClassVar[str] = "unsupported"
    update_id: int


type Update = (
    MessageUpdate
    | BusinessConnectionUpdate
    | BusinessMessageUpdate
    | CallbackUpdate
    | WidgetQueryUpdate
    | BotMessageUpdate
    | GuestMessageUpdate
    | InlineQueryUpdate
    | ManagedBotUpdate
    | PreCheckoutUpdate
    | PaymentUpdate
    | UnsupportedUpdate
)


@dataclass(frozen=True)
class SurfaceCapabilities:
    private_context: bool
    ephemeral: bool
    checklist_native: bool


def is_stop_command(update: BusinessMessageUpdate) -> bool:
    return (
        not update.edited
        and not update.is_bot
        and not update.done_task_ids
        and update.content_kind == "text"
        and (update.text or "").lower().split(maxsplit=1)[:1] == ["/stop"]
    )
