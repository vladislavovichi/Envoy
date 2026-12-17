from datetime import datetime, timedelta
from uuid import UUID

from envoy.app.journal import SessionJournal
from envoy.app.personal_cabinet import personal_card
from envoy.app.personal_plan import PersonalPlan, Subscription
from envoy.app.renderer import CardRenderer
from envoy.crypto.keys import SigningKey
from envoy.domain.events import MandateAttested
from envoy.domain.ids import MandateId, OwnerId, owner_for_user, owner_stream
from envoy.domain.telegram import CallbackUpdate, InlineButton, ReplyMarkup
from envoy.llm.translator import (
    MandateDraftWire,
    MissingMeetingDetails,
    TranslationFailed,
    Translator,
    UnsupportedTemplate,
)
from envoy.mandate.commitment import attestation_bytes, commitment_digest
from envoy.mandate.ports import MandateNotFound, MandateStateError, MandateStore
from envoy.ports.clock import Clock
from envoy.ports.rng import Rng
from envoy.telegram.formatting import heading_entities, miniapp_markup
from envoy.telegram.ports import CallbackAnswerer, MessageEditor, MessageSender, SendRejected

ONBOARDING = (
    "Добро пожаловать в Envoy\n\n"
    "Вы выбираете удобные время и место. Envoy договаривается о встрече в Telegram.\n\n"
    "1. Напишите, когда и где вам удобно. Проверьте и сохраните условия.\n"
    "2. Добавьте Envoy через настройки Telegram для бизнеса → Чат-боты.\n"
    "3. Отправьте /envoy в чате с собеседником. Чтобы остановить переговоры, отправьте /stop.\n\n"
    "Модель доверия\n"
    "Собеседник видит варианты, которые предлагает Envoy. Оператор хранит данные переговоров. "
    "Когда понадобится ваше решение, я напишу сюда."
)
UNSUPPORTED = "Envoy помогает договариваться о встречах. Напишите, когда и где вам удобно."
NOT_PARSED = "Не удалось определить условия встречи. Напишите удобное время и место."
MISSING_TIME = (
    "Место понял. В какой день и во сколько вам удобно встретиться? "
    "Можно ответить отдельным сообщением."
)
MISSING_PLACE = "Время понял. Где вам удобно встретиться? " "Можно ответить отдельным сообщением."
MISSING_TIME_AND_PLACE = (
    "Укажите, когда и где вам удобно встретиться. Например, завтра с 18:00 до 19:00 в кафе Север."
)
_CONTEXT_TTL = timedelta(minutes=30)
MINIAPP_WELCOME = (
    "Envoy · помощник для встреч\n\n"
    "Envoy договаривается с собеседниками об удобном времени и месте в Telegram.\n\n"
    "Условия, встречи и настройки — в Mini App. Сюда Envoy присылает итог и напоминания."
)


class OwnerFlow:
    def __init__(
        self,
        translator: Translator,
        mandates: MandateStore,
        sender: MessageSender,
        answerer: CallbackAnswerer,
        journal: SessionJournal,
        signing_key: SigningKey,
        renderer: CardRenderer,
        clock: Clock,
        timezone: str,
        rng: Rng,
        *,
        miniapp_url: str | None = None,
    ) -> None:
        self._translator = translator
        self._mandates = mandates
        self._sender = sender
        self._answerer = answerer
        self._journal = journal
        self._signing_key = signing_key
        self._renderer = renderer
        self._clock = clock
        self._timezone = timezone
        self._rng = rng
        self.miniapp_url = miniapp_url
        self._pending: dict[tuple[OwnerId, int], tuple[datetime, MandateDraftWire]] = {}

    async def on_start(self, chat_id: int, callback: CallbackUpdate | None = None) -> None:
        if self.miniapp_url is not None:
            await self._miniapp_message(chat_id, MINIAPP_WELCOME, callback=callback)
            return
        await self._sender.send_message(
            chat_id, ONBOARDING, entities=heading_entities(ONBOARDING, ("/envoy", "/stop"))
        )

    async def on_admin_invite_redeemed(self, user_id: int, accepted: bool, *, member: bool) -> None:
        title = "Доступ к Envoy получен" if member else "Права администратора получены"
        invalid = "Код недействителен, уже использован или истёк."
        if self.miniapp_url is not None:
            if accepted:
                await self._miniapp_message(
                    user_id, f"{title}\n\nВстречи и настройки доступны в Mini App."
                )
            else:
                text = f"Приглашение не принято\n\n{invalid}"
                await self._sender.send_message(user_id, text, entities=heading_entities(text))
            return
        await self._sender.send_message(
            user_id, f"{title}. Откройте /menu." if accepted else invalid
        )

    async def on_subscription_required(self, user_id: int) -> None:
        await self._miniapp_message(
            user_id,
            "Нужна подписка\n\nЧтобы продолжить, откройте профиль в Mini App.",
        )

    async def _miniapp_message(
        self, user_id: int, text: str, *, callback: CallbackUpdate | None = None
    ) -> None:
        assert self.miniapp_url is not None
        markup = miniapp_markup(self.miniapp_url, rich=True)
        entities = heading_entities(text)
        if callback is not None:
            await self._answerer.answer_callback(callback.callback_id)
            if callback.message_id is not None and isinstance(self._sender, MessageEditor):
                try:
                    await self._sender.edit_message(
                        user_id, callback.message_id, text, reply_markup=markup, entities=entities
                    )
                    return
                except SendRejected:
                    pass
        await self._sender.send_message(user_id, text, reply_markup=markup, entities=entities)

    async def acknowledge_business_chat(self, callback: CallbackUpdate) -> None:
        await self._answerer.answer_callback(callback.callback_id)

    async def show_business_chat(
        self,
        user_id: int,
        title: str,
        status: str,
        button: InlineButton | None,
        callback: CallbackUpdate | None,
    ) -> None:
        text = f"{title}\n\n{status}"
        markup = ReplyMarkup(((button,),), rich=True) if button is not None else None
        entities = heading_entities(text)
        if (
            callback is not None
            and callback.message_id is not None
            and isinstance(self._sender, MessageEditor)
        ):
            try:
                await self._sender.edit_message(
                    user_id, callback.message_id, text, reply_markup=markup, entities=entities
                )
                return
            except SendRejected:
                pass
        await self._sender.send_message(user_id, text, reply_markup=markup, entities=entities)

    async def on_personal_start(
        self,
        user_id: int,
        plan: PersonalPlan,
        callback: CallbackUpdate | None,
        *,
        connected: bool,
        can_reply: bool,
        subscription: Subscription | None = None,
        administrator: bool = False,
        subscribed: bool = True,
        paid: bool = False,
        action: str | None = None,
        calendar_url: str | None = None,
        admin_url: str | None = None,
        admin_invite: str | None = None,
    ) -> None:
        if callback is not None:
            await self._answerer.answer_callback(callback.callback_id)
        card = personal_card(
            action or (None if callback is None else callback.data),
            plan,
            subscription=subscription,
            administrator=administrator,
            subscribed=subscribed,
            paid=paid,
            calendar_url=calendar_url,
            admin_url=admin_url,
            admin_invite=admin_invite,
            connected=connected,
            can_reply=can_reply,
            has_preferences=can_reply
            and await self._mandates.active(owner_for_user(user_id)) is not None,
        )
        markup = card.markup()
        commands = ("/envoy", "/stop") if admin_invite is None else (f"/start {admin_invite}",)
        entities = heading_entities(card.text, commands)
        if (
            callback is not None
            and callback.message_id is not None
            and isinstance(self._sender, MessageEditor)
        ):
            try:
                await self._sender.edit_message(
                    user_id, callback.message_id, card.text, reply_markup=markup, entities=entities
                )
                return
            except SendRejected:
                pass
        await self._sender.send_message(user_id, card.text, reply_markup=markup, entities=entities)

    async def on_text(self, owner: OwnerId, chat_id: int, text: str) -> None:
        now = self._clock.now()
        key = (owner, chat_id)
        self._pending = {
            pending_key: pending
            for pending_key, pending in self._pending.items()
            if pending[0] > now
        }
        if text.strip() == "/cancel":
            self._pending.pop(key, None)
            await self._sender.send_message(
                chat_id, "Начнём заново. Когда и где вам удобно встретиться?"
            )
            return
        pending = self._pending.get(key)
        try:
            mandate = await self._translator.draft_mandate(
                text, now, self._timezone, previous=pending[1] if pending is not None else None
            )
        except UnsupportedTemplate:
            await self._sender.send_message(chat_id, UNSUPPORTED)
            return
        except MissingMeetingDetails as error:
            if error.time_missing and error.place_missing:
                message = MISSING_TIME_AND_PLACE
            elif error.time_missing:
                message = MISSING_TIME
            else:
                message = MISSING_PLACE
            if not (error.time_missing and error.place_missing):
                self._pending[key] = (now + _CONTEXT_TTL, error.draft)
            await self._sender.send_message(chat_id, message)
            return
        except TranslationFailed:
            if pending is None:
                message = NOT_PARSED
            else:
                message = MISSING_TIME if not pending[1].time_slots else MISSING_PLACE
            await self._sender.send_message(chat_id, message)
            return
        draft = await self._mandates.save_draft(owner, mandate, self._rng.token_bytes(32))
        self._pending.pop(key, None)
        card = self._renderer.mandate_draft(draft.mandate, draft.id)
        await self._sender.send_message(
            chat_id, card.text, reply_markup=card.markup(), entities=heading_entities(card.text)
        )

    async def on_callback(self, owner: OwnerId, callback: CallbackUpdate) -> None:
        action, _, raw_id = callback.data.partition(":")
        try:
            draft = await self._mandates.get(MandateId(UUID(raw_id)))
        except ValueError, MandateNotFound:
            await self._answerer.answer_callback(callback.callback_id, "Черновик не найден")
            return
        if draft.owner != owner:
            await self._answerer.answer_callback(callback.callback_id, "Черновик не найден")
            return
        try:
            if action == "mandate_cancel":
                await self._mandates.discard(draft.id)
                await self._answerer.answer_callback(callback.callback_id, "Черновик отменён")
                return
            signature = self._signing_key.sign(attestation_bytes(draft.mandate))
            active = await self._mandates.activate(draft.id, signature)
        except MandateStateError:
            await self._answerer.answer_callback(callback.callback_id, "Уже обработано")
            return
        await self._journal.append(
            owner_stream(owner),
            MandateAttested(mandate_id=active.id, version=active.version),
            commitment_digest(active.mandate, active.salt),
        )
        await self._answerer.answer_callback(callback.callback_id, "Условия сохранены")
        if callback.chat_id is not None:
            text = (
                "Условия сохранены\n\n"
                "Чтобы начать переговоры, отправьте /envoy в чате с собеседником.\n\n"
                f"Условия версии {active.version} действуют для новых встреч."
            )
            await self._sender.send_message(
                callback.chat_id, text, entities=heading_entities(text, ("/envoy",))
            )
