import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence
from contextlib import aclosing
from dataclasses import asdict, replace
from datetime import UTC, datetime
from functools import partial
from hmac import compare_digest
from typing import Any, ClassVar

import structlog
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.methods import TelegramMethod
from aiohttp import ClientConnectorDNSError, ClientConnectorError, ClientSSLError, web
from tenacity import AsyncRetrying, retry_if_exception_type

from envoy.domain.telegram import (
    BotMessageUpdate,
    BusinessConnection,
    BusinessMessageUpdate,
    CallbackUpdate,
    InlineButton,
    MessageUpdate,
    ReplyMarkup,
    SentMessage,
    SurfaceCapabilities,
    TextEntity,
    Update,
    WidgetQueryUpdate,
    is_stop_command,
)
from envoy.locale import tr
from envoy.observability.metrics import observe
from envoy.payments.stars_api import (
    Gift,
    StarsRejected,
    StarsUnavailable,
    StarTransaction,
)
from envoy.protocol.envelope import PREFIX_PATTERN
from envoy.telegram.formatting import heading_entities, rich_card_html
from envoy.telegram.inbox import (
    InboxEntry,
    IncomingUpdate,
    MemoryUpdateInbox,
    UpdateDelivery,
    UpdateInbox,
    retry_delivery,
)
from envoy.telegram.mapping import ALLOWED_UPDATES, map_business_connection, map_update
from envoy.telegram.outbound import (
    RetryAfter,
    TelegramConnectError,
    TransientSendError,
    telegram_retry_wait,
)
from envoy.telegram.ports import QueryExpired, SendRejected, TopicUnavailable, WidgetRejected

logger = structlog.get_logger()

NOT_MODIFIED = "message is not modified"
EXPIRED_QUERY_MARKERS = ("query is too old", "query id is invalid", "query_id_invalid")
_REQUEST_TIMEOUT = 10
_LONG_POLL_TIMEOUT = 20
_POLL_REQUEST_TIMEOUT = _LONG_POLL_TIMEOUT + 10


class BotApiError(SendRejected):
    def __init__(self, description: str = "") -> None:
        self.description = description
        super().__init__("Telegram rejected the request")


class RawMethod(TelegramMethod[Any]):
    __api_method__: ClassVar[str] = ""
    __returning__: ClassVar[Any] = Any


def _star_transaction(raw: Mapping[str, Any]) -> StarTransaction:
    incoming = "source" in raw
    partner = raw.get("source") or raw.get("receiver") or {}
    gift = partner.get("gift") or {}
    return StarTransaction(
        id=str(raw["id"]),
        amount=int(raw["amount"]),
        direction="incoming" if incoming else "outgoing",
        kind=str(partner.get("transaction_type", "")),
        user_id=int((partner.get("user") or {}).get("id", 0)),
        at=datetime.fromtimestamp(int(raw["date"]), UTC),
        payload=partner.get("invoice_payload"),
        gift_id=gift.get("id"),
    )


class AiogramAdapter:
    capabilities = SurfaceCapabilities(private_context=True, ephemeral=False, checklist_native=True)

    def __init__(self, token: str, api_base: str, inbox: UpdateInbox | None = None) -> None:
        session = AiohttpSession(api=TelegramAPIServer.from_base(api_base))
        self._bot = Bot(token, session=session)
        self._closed = False
        self._close_event = asyncio.Event()
        self._inbox = inbox if inbox is not None else MemoryUpdateInbox()
        self._inbox_ready = asyncio.Event()
        self._priority_ready = asyncio.Event()
        self._uses_webhook = False
        self._username: str | None = None
        self._bot_id: int | None = int(token.split(":", 1)[0]) if token[:1].isdigit() else None

    async def _poll_sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._close_event.wait(), timeout=seconds)
        except TimeoutError:
            pass

    async def call_raw(self, method: str, **params: Any) -> Any:
        request = RawMethod(**params)
        object.__setattr__(request, "__api_method__", method)
        with observe("telegram_api", method) as result:
            try:
                timeout = _POLL_REQUEST_TIMEOUT if method == "getUpdates" else _REQUEST_TIMEOUT
                return await self._bot(request, request_timeout=timeout)
            except TelegramRetryAfter as exc:
                result.outcome = "rate_limited"
                raise RetryAfter(float(exc.retry_after)) from None
            except TelegramNetworkError as exc:
                cause = exc.__cause__
                if isinstance(cause, ClientConnectorError) and not isinstance(
                    cause, ClientSSLError | ClientConnectorDNSError
                ):
                    result.outcome = "connect_error"
                    raise TelegramConnectError("Could not connect to Telegram") from None
                result.outcome = "transient_error"
                raise TransientSendError("Telegram transport temporarily unavailable") from None
            except TelegramServerError:
                result.outcome = "transient_error"
                raise TransientSendError("Telegram transport temporarily unavailable") from None
            except TelegramAPIError as exc:
                result.outcome = "rejected"
                raise BotApiError(str(exc.message)) from None

    async def ping(self) -> bool:
        bot = await self.call_raw("getMe")
        return isinstance(bot, dict) and bot.get("is_bot") is True

    async def get_business_connection(self, connection_id: str) -> BusinessConnection | None:
        try:
            async with asyncio.timeout(5):
                raw = await self.call_raw(
                    "getBusinessConnection", business_connection_id=connection_id
                )
        except BotApiError, RetryAfter, TransientSendError, TimeoutError:
            return None
        if not isinstance(raw, dict):
            return None
        try:
            return map_business_connection(raw)
        except KeyError, TypeError, ValueError, AttributeError:
            return None

    async def send_business_typing(self, connection_id: str, chat_id: int) -> bool:
        try:
            result = await self.call_raw(
                "sendChatAction",
                business_connection_id=connection_id,
                chat_id=chat_id,
                action="typing",
            )
        except BotApiError:
            return False
        return result is True

    @staticmethod
    def _markup(reply_markup: ReplyMarkup) -> dict[str, Any]:
        rows = []
        for row in reply_markup.buttons:
            buttons = []
            for button in row:
                if not isinstance(button, InlineButton):
                    button = InlineButton(button[0], button[1])
                raw: dict[str, Any] = {"text": button.text}
                if button.web_app_url is not None:
                    raw["web_app"] = {"url": button.web_app_url}
                elif button.url is not None:
                    raw["url"] = button.url
                else:
                    raw["callback_data"] = button.data
                if button.style is not None:
                    raw["style"] = button.style
                buttons.append(raw)
            rows.append(buttons)
        return {"inline_keyboard": rows}

    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        reply_markup: ReplyMarkup | None = None,
        business_connection_id: str | None = None,
        thread_id: int | None = None,
        entities: tuple[TextEntity, ...] = (),
    ) -> SentMessage:
        params: dict[str, Any] = {"chat_id": chat_id}
        if business_connection_id is not None:
            params["business_connection_id"] = business_connection_id
        if thread_id is not None:
            params["message_thread_id"] = thread_id
        wire = (
            business_connection_id is None
            and reply_markup is None
            and PREFIX_PATTERN.fullmatch(text) is not None
        )
        if wire:
            response = await self.call_raw("sendMessage", text=text, **params)
        else:
            response = await self._write_chat_text(
                params, text, reply_markup, entities or heading_entities(text)
            )
        return SentMessage(int(response["message_id"]), int(response["chat"]["id"]), text)

    async def _write_chat_text(
        self,
        params: dict[str, Any],
        text: str,
        markup: ReplyMarkup | None,
        entities: tuple[TextEntity, ...],
        *,
        keyboard: dict[str, Any] | None = None,
    ) -> Any:
        editing = "message_id" in params
        if keyboard is None and markup is not None:
            keyboard = self._markup(markup)
        embedded = markup if markup is not None and markup.rich else None
        fallback = {"reply_markup": keyboard} if keyboard is not None else {}
        try:
            return await self.call_raw(
                "editMessageText" if editing else "sendRichMessage",
                rich_message={"html": rich_card_html(text, embedded, entities)},
                **params,
                **({} if embedded is not None else fallback),
            )
        except BotApiError as exc:
            if editing and NOT_MODIFIED in exc.description.lower():
                return None
            if markup is not None and not markup.allow_fallback:
                raise
        try:
            return await self.call_raw(
                "editMessageText" if editing else "sendMessage",
                text=text,
                entities=[asdict(entity) for entity in entities],
                **params,
                **fallback,
            )
        except BotApiError as exc:
            if editing and NOT_MODIFIED in exc.description.lower():
                return None
            raise

    async def edit_message(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: ReplyMarkup | None,
        entities: tuple[TextEntity, ...] = (),
    ) -> None:
        await self._write_chat_text(
            {"chat_id": chat_id, "message_id": message_id},
            text,
            reply_markup,
            entities or heading_entities(text),
        )

    async def create_topic(self, chat_id: int, title: str) -> int:
        try:
            response = await self.call_raw("createForumTopic", chat_id=chat_id, name=title[:128])
        except BotApiError:
            raise TopicUnavailable("Topic cannot be created") from None
        return int(response["message_thread_id"])

    async def send_checklist(
        self, chat_id: int, business_connection_id: str, title: str, items: Sequence[str]
    ) -> SentMessage:
        response = await self.call_raw(
            "sendChecklist",
            business_connection_id=business_connection_id,
            chat_id=chat_id,
            checklist={
                "title": title[:255],
                "tasks": [
                    {"id": index + 1, "text": item[:100]} for index, item in enumerate(items)
                ],
                "others_can_mark_tasks_as_done": True,
            },
        )
        return SentMessage(int(response["message_id"]), int(response["chat"]["id"]), title)

    async def _stars_call(self, method: str, **params: Any) -> Any:
        try:
            return await self.call_raw(method, **params)
        except BotApiError as exc:
            raise StarsRejected(exc.description) from None
        except RetryAfter, TransientSendError:
            raise StarsUnavailable("Telegram is temporarily unavailable") from None

    async def send_invoice(
        self, chat_id: int, title: str, description: str, payload: str, amount: int
    ) -> None:
        await self._stars_call(
            "sendInvoice",
            chat_id=chat_id,
            title=title,
            description=description,
            payload=payload,
            provider_token="",
            currency="XTR",
            prices=[{"label": title, "amount": amount}],
        )

    async def answer_pre_checkout(
        self, query_id: str, ok: bool, error_message: str | None = None
    ) -> None:
        params: dict[str, Any] = {"pre_checkout_query_id": query_id, "ok": ok}
        if error_message is not None:
            params["error_message"] = error_message
        await self._stars_call("answerPreCheckoutQuery", **params)

    async def refund_star_payment(self, user_id: int, telegram_charge_id: str) -> None:
        await self._stars_call(
            "refundStarPayment",
            user_id=user_id,
            telegram_payment_charge_id=telegram_charge_id,
        )

    async def star_transactions(self, offset: int, limit: int) -> list[StarTransaction]:
        response = await self._stars_call("getStarTransactions", offset=offset, limit=limit)
        return [_star_transaction(item) for item in response["transactions"]]

    async def available_gifts(self) -> list[Gift]:
        response = await self._stars_call("getAvailableGifts")
        return [
            Gift(
                str(item["id"]),
                int(item["star_count"]),
                bool(item.get("is_premium", False)),
                item.get("remaining_count"),
                item.get("personal_remaining_count"),
            )
            for item in response["gifts"]
        ]

    async def send_gift(self, user_id: int, gift_id: str, text: str) -> None:
        await self._stars_call(
            "sendGift", user_id=user_id, gift_id=gift_id, text=text, pay_for_upgrade=False
        )

    async def answer_callback(
        self, callback_id: str, text: str | None = None, *, show_alert: bool = False
    ) -> None:
        params: dict[str, Any] = {"callback_query_id": callback_id}
        if text is not None:
            params["text"] = text[:200]
        if show_alert:
            params["show_alert"] = True
        await self.call_raw("answerCallbackQuery", **params)

    async def send_widget(
        self,
        chat_id: int,
        html: str,
        state: str,
        caption: str,
        *,
        thread_id: int | None,
        allow_queries: bool,
        reply_markup: ReplyMarkup | None = None,
    ) -> int:
        params: dict[str, Any] = {
            "chat_id": chat_id,
            "html": html,
            "chat_data": state,
            "caption": caption,
            "allow_queries": allow_queries,
        }
        if thread_id is not None:
            params["message_thread_id"] = thread_id
        if reply_markup is not None:
            params["reply_markup"] = self._markup(reply_markup)
        try:
            response = await self.call_raw("sendWidget", **params)
        except BotApiError as exc:
            raise WidgetRejected(exc.description) from None
        return int(response["message_id"])

    async def edit_widget(self, chat_id: int, message_id: int, state: str) -> None:
        try:
            await self.call_raw(
                "editMessageWidgetData", chat_id=chat_id, message_id=message_id, chat_data=state
            )
        except BotApiError as exc:
            if NOT_MODIFIED in exc.description.lower():
                return
            raise WidgetRejected(exc.description) from None

    async def answer_widget(self, query_id: str, data: str, *, deadline: datetime) -> None:
        remaining = (deadline - datetime.now(UTC)).total_seconds()
        if remaining <= 0:
            raise QueryExpired("Widget query answer deadline passed")
        try:
            async with asyncio.timeout(remaining):
                await self.call_raw("answerWidgetQuery", widget_query_id=query_id, data=data)
        except TimeoutError:
            raise QueryExpired("Widget query answer deadline passed") from None
        except BotApiError as exc:
            if any(marker in exc.description.lower() for marker in EXPIRED_QUERY_MARKERS):
                raise QueryExpired("Widget query expired") from None
            raise WidgetRejected(exc.description) from None

    async def _me(self) -> None:
        response = await self.call_raw("getMe")
        self._username = str(response["username"])
        self._bot_id = int(response["id"])

    async def bot_username(self) -> str:
        if self._username is None:
            await self._me()
        assert self._username is not None
        return self._username

    async def bot_id(self) -> int:
        if self._bot_id is None:
            await self._me()
        assert self._bot_id is not None
        return self._bot_id

    async def answer_guest(self, query_id: str, result: Mapping[str, Any]) -> None:
        await self.call_raw("answerGuestQuery", guest_query_id=query_id, result=dict(result))

    async def answer_inline(self, query_id: str, results: Sequence[Mapping[str, Any]]) -> None:
        await self.call_raw(
            "answerInlineQuery",
            inline_query_id=query_id,
            results=[dict(result) for result in results],
            cache_time=0,
            is_personal=True,
        )

    async def set_name(self, name: str) -> None:
        await self.call_raw("setMyName", name=name[:64])

    async def request_managed_bot(
        self, chat_id: int, request_id: int, name: str, username: str
    ) -> None:
        button = {
            "text": tr("managed_agent.create_button"),
            "request_managed_bot": {
                "request_id": request_id,
                "suggested_name": name,
                "suggested_username": username,
            },
        }
        text = tr("managed_agent.create_prompt")
        await self._write_chat_text(
            {"chat_id": chat_id},
            text,
            None,
            heading_entities(text),
            keyboard={
                "keyboard": [[button]],
                "one_time_keyboard": True,
                "resize_keyboard": True,
            },
        )

    async def managed_bot_token(self, bot_id: int) -> str:
        return str(await self.call_raw("getManagedBotToken", user_id=bot_id))

    async def replace_managed_bot_token(self, bot_id: int) -> str:
        return str(await self.call_raw("replaceManagedBotToken", user_id=bot_id))

    async def set_managed_bot_access(
        self, bot_id: int, restricted: bool, user_ids: Sequence[int]
    ) -> None:
        params: dict[str, Any] = {"user_id": bot_id, "is_access_restricted": restricted}
        if restricted:
            params["added_user_ids"] = list(user_ids)
        await self.call_raw("setManagedBotAccessSettings", **params)

    async def set_description(self, text: str) -> None:
        await self.call_raw("setMyDescription", description=text[:512])

    async def set_private_commands(self, commands: Mapping[str, str]) -> None:
        await self.call_raw(
            "setMyCommands",
            commands=[
                {"command": name, "description": description}
                for name, description in commands.items()
            ],
            scope={"type": "all_private_chats"},
        )

    async def set_menu_url(self, url: str, *, text: str) -> None:
        await self.call_raw(
            "setChatMenuButton",
            menu_button={"type": "web_app", "text": text, "web_app": {"url": url}},
        )

    async def _own(self, update: Update) -> Update:
        if isinstance(update, BotMessageUpdate):
            return replace(update, bot_id=await self.bot_id())
        return update

    @staticmethod
    def _map_update(raw: dict[str, Any]) -> Update:
        return map_update(raw)

    def _incoming(self, raw: dict[str, Any]) -> IncomingUpdate:
        update = self._map_update(raw)
        dialog = None
        if isinstance(update, BusinessMessageUpdate):
            dialog = (update.connection_id, update.chat_id)
        elif isinstance(
            update, (MessageUpdate, BotMessageUpdate, CallbackUpdate, WidgetQueryUpdate)
        ):
            if update.chat_id is not None:
                dialog = ("", update.chat_id)
        return IncomingUpdate(
            update.update_id,
            raw,
            dialog,
            isinstance(update, BusinessMessageUpdate) and is_stop_command(update),
        )

    def _wake_inbox(self) -> None:
        self._inbox_ready.set()
        self._priority_ready.set()

    async def ingest_updates(self) -> None:
        if self._uses_webhook:
            await self._close_event.wait()
            return
        bot_id = await self.bot_id()
        offset = 0
        while not self._closed:
            responses = await self._poll(offset)
            batch = sorted(map(self._incoming, responses), key=lambda update: update.update_id)
            if batch:
                await retry_delivery(partial(self._inbox.put, bot_id, batch))
                offset = batch[-1].update_id + 1
                self._wake_inbox()

    async def inbox_deliveries(self, *, priority: bool | None) -> AsyncGenerator[UpdateDelivery]:
        bot_id = await self.bot_id()
        wake = self._priority_ready if priority else self._inbox_ready
        while not self._closed:
            wake.clear()
            entry = await retry_delivery(
                partial(self._inbox.ready, bot_id, datetime.now(UTC), priority=priority)
            )
            if entry is not None:
                yield await self._delivery(bot_id, entry)
                continue
            try:
                await asyncio.wait_for(wake.wait(), timeout=1)
            except TimeoutError:
                pass

    async def _delivery(self, bot_id: int, entry: InboxEntry) -> UpdateDelivery:
        return UpdateDelivery(
            await self._own(self._map_update(entry.update.payload)),
            partial(self._inbox.complete, bot_id, entry),
            partial(self._inbox.complete, bot_id, entry, supersede=True),
            partial(self._inbox.current, bot_id, entry),
            partial(self._demote, bot_id, entry),
            partial(self._inbox.fail, bot_id, entry),
            entry.attempts,
        )

    async def _demote(self, bot_id: int, entry: InboxEntry) -> None:
        await self._inbox.demote(bot_id, entry)
        self._wake_inbox()

    async def updates(self) -> AsyncIterator[Update]:
        async with aclosing(self.deliveries()) as stream:
            async for delivery in stream:
                yield delivery.update
                if delivery.acknowledge is not None:
                    await delivery.acknowledge()

    async def deliveries(self) -> AsyncGenerator[UpdateDelivery]:
        bot_id = await self.bot_id()
        position = offset = 0
        while not self._closed:
            self._inbox_ready.clear()
            entries = await retry_delivery(partial(self._inbox.pending, bot_id, position))
            if entries:
                for entry in entries:
                    position = entry.position
                    yield await self._delivery(bot_id, entry)
                continue
            if self._uses_webhook:
                await self._inbox_ready.wait()
                continue
            responses = await self._poll(offset)
            batch = sorted(map(self._incoming, responses), key=lambda update: update.update_id)
            if batch:
                await retry_delivery(partial(self._inbox.put, bot_id, batch))
                offset = batch[-1].update_id + 1

    async def _poll(self, offset: int) -> list[dict[str, Any]]:
        async for attempt in AsyncRetrying(
            retry=retry_if_exception_type((RetryAfter, TransientSendError)),
            wait=lambda state: telegram_retry_wait(state, 60),
            sleep=self._poll_sleep,
            reraise=True,
        ):
            with attempt:
                if self._closed:
                    return []
                result: list[dict[str, Any]] = await self.call_raw(
                    "getUpdates",
                    offset=offset,
                    timeout=_LONG_POLL_TIMEOUT,
                    allowed_updates=list(ALLOWED_UPDATES),
                )
                return result
        raise AssertionError("Polling retry loop exhausted")

    async def set_webhook(self, url: str, secret_token: str) -> None:
        await self.call_raw(
            "setWebhook",
            url=url,
            secret_token=secret_token,
            max_connections=1,
            allowed_updates=list(ALLOWED_UPDATES),
        )

    def webhook_app(self, secret_token: str) -> web.Application:
        if not secret_token:
            raise ValueError("Webhook secret cannot be empty")
        self._uses_webhook = True

        async def receive(request: web.Request) -> web.Response:
            supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if not compare_digest(supplied, secret_token):
                raise web.HTTPUnauthorized()
            if self._closed:
                raise web.HTTPServiceUnavailable()
            update = self._incoming(await request.json())
            try:
                await self._inbox.put(await self.bot_id(), [update])
            except Exception:
                logger.warning("webhook_inbox_write_failed", update_id=update.update_id)
                raise web.HTTPServiceUnavailable() from None
            self._wake_inbox()
            return web.json_response({"ok": True})

        app = web.Application()
        app.router.add_post("/webhook", receive)
        return app

    async def close(self) -> None:
        self._closed = True
        self._close_event.set()
        self._wake_inbox()
        await self._bot.session.close()
