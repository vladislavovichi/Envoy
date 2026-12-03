from datetime import datetime, timedelta
from uuid import UUID

from envoy.app.journal import SessionJournal
from envoy.app.personal_plan import PersonalPlan
from envoy.app.renderer import REPLY_PERMISSION, CardRenderer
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
from envoy.telegram.formatting import heading_entities
from envoy.telegram.ports import CallbackAnswerer, MessageSender

ONBOARDING = (
    "Ваш Envoy\n\n"
    "Я договариваюсь о встречах в Telegram в пределах условий, которые вы задаёте.\n\n"
    "1. Напишите здесь, когда и где вам удобно. Проверьте и сохраните карточку.\n"
    "2. Добавьте Envoy в настройках Telegram для бизнеса → Чат-боты.\n"
    "3. Отправьте /envoy в чате с собеседником. Чтобы остановить переговоры, отправьте /stop.\n\n"
    "Модель доверия\n"
    "Собеседник видит предложенные варианты. Оператор сервиса хранит данные переговоров. "
    "Когда понадобится ваше решение, я напишу сюда."
)
UNSUPPORTED = "Пока я умею договариваться только о встречах (время и место)."
NOT_PARSED = "Не получилось разобрать описание. Перечислите удобные время и места."
MISSING_TIME = (
    "Место понял. В какой день и во сколько вам удобно встретиться? "
    "Можно ответить отдельным сообщением."
)
MISSING_PLACE = "Время понял. Где вам удобно встретиться? " "Можно ответить отдельным сообщением."
MISSING_TIME_AND_PLACE = (
    "Укажите, когда и где вам удобно встретиться. Например, завтра в 18:00 в кафе Север."
)
_CONTEXT_TTL = timedelta(minutes=30)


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
        self._pending: dict[tuple[OwnerId, int], tuple[datetime, MandateDraftWire]] = {}

    async def on_start(self, chat_id: int) -> None:
        await self._sender.send_message(
            chat_id, ONBOARDING, entities=heading_entities(ONBOARDING, ("/envoy", "/stop"))
        )

    async def on_personal_start(
        self,
        user_id: int,
        plan: PersonalPlan,
        callback: CallbackUpdate | None,
        *,
        connected: bool,
        can_reply: bool,
    ) -> None:
        action = None if callback is None else callback.data
        if callback is not None:
            await self._answerer.answer_callback(callback.callback_id)
        if action == "personal:setup":
            text = (
                "Подключение Envoy\n\n"
                "1. В Telegram откройте Настройки → Telegram для бизнеса → Чат-боты.\n"
                "2. Выберите Envoy. Укажите чаты и разрешите боту отвечать от вашего имени.\n"
                "3. Вернитесь сюда и нажмите «Проверить подключение».\n\n"
                "Envoy обрабатывает сообщения в выбранных чатах, чтобы согласовать встречу."
            )
            button = InlineButton("Проверить подключение", "personal:home", "primary")
        elif connected and not can_reply:
            text = f"Envoy ждёт разрешения\n\n{REPLY_PERMISSION}"
            button = InlineButton("Проверить подключение", "personal:home", "primary")
        elif action == "personal:preferences" and connected:
            text = (
                "Когда и где вам удобно?\n\n"
                "Напишите сюда подходящие варианты одним сообщением. "
                "Я соберу их в карточку, которую вы сможете проверить перед сохранением.\n\n"
                "Например, завтра в 18:00 или 19:00, в кафе «Север»."
            )
            button = InlineButton("К началу", "personal:home")
        elif connected:
            has_preferences = await self._mandates.active(owner_for_user(user_id)) is not None
            next_step = (
                "Ваши условия готовы. Отправьте /envoy в чате с собеседником, "
                "чтобы начать переговоры."
                if has_preferences
                else "Задайте время и место, затем отправьте /envoy в чате с собеседником."
            )
            text = (
                "Envoy подключён\n\n"
                f"{next_step} "
                "Когда понадобится ваше решение, я напишу сюда.\n\n"
                f"Лимит одновременно активных встреч — {plan.active_meetings}.\n"
                "Чтобы остановить переговоры, отправьте /stop в том же чате."
            )
            label = "Изменить время и место" if has_preferences else "Задать время и место"
            button = InlineButton(label, "personal:preferences", "primary")
        elif action == "personal:home":
            text = (
                "Подключение пока не найдено\n\n"
                "Откройте настройки Telegram для бизнеса и проверьте, что Envoy добавлен "
                "в разделе «Чат-боты»."
            )
            button = InlineButton("Как подключить Envoy", "personal:setup", "primary")
        else:
            text = (
                "Envoy для ваших встреч\n\n"
                "Выберите удобное время и место. Envoy согласует встречу с собеседником "
                "в Telegram и пришлёт итог сюда."
            )
            button = InlineButton("Как подключить Envoy", "personal:setup", "primary")
        await self._sender.send_message(
            user_id,
            text,
            reply_markup=ReplyMarkup(((button,),)),
            entities=heading_entities(text, ("/envoy", "/stop")),
        )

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
                chat_id, "Начнём заново. Когда и где хотите встретиться?"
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
        await self._answerer.answer_callback(callback.callback_id, "Мандат активирован")
        if callback.chat_id is not None:
            text = (
                "Условия сохранены\n\n"
                "Отправьте /envoy в чате с собеседником, чтобы начать переговоры.\n\n"
                f"Условия версии {active.version} действуют для новых встреч."
            )
            await self._sender.send_message(
                callback.chat_id, text, entities=heading_entities(text, ("/envoy",))
            )
