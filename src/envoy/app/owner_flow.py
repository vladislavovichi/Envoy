from datetime import datetime, timedelta
from uuid import UUID

from envoy.app.journal import SessionJournal
from envoy.app.personal_plan import PersonalPlan
from envoy.app.renderer import CardRenderer
from envoy.crypto.keys import SigningKey
from envoy.domain.events import MandateAttested
from envoy.domain.ids import MandateId, OwnerId, owner_stream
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
from envoy.telegram.ports import CallbackAnswerer, MessageSender

ONBOARDING = (
    "Я Envoy — агент, который договаривается о встречах от вашего имени.\n\n"
    "Как это работает:\n"
    "1. Опишите здесь, когда и где вам удобно встретиться. Я покажу черновик мандата — "
    "проверьте значения и подтвердите кнопкой. Без подтверждения я ничего не делаю.\n"
    "2. Подключите меня как чат-бота: Настройки → Telegram для бизнеса → Чат-боты.\n"
    "3. В чате с собеседником напишите /envoy — я представлюсь как ваш ИИ-агент и начну "
    "переговоры. /stop там же останавливает сессию.\n\n"
    "Модель доверия: собеседник видит только предложения, ваши границы и приоритеты "
    "остаются приватными. Оператор платформы технически хранит данные обеих сторон; "
    "решения и эскалации приходят только сюда, в личный чат."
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
        await self._sender.send_message(chat_id, ONBOARDING)

    async def on_personal_start(
        self, user_id: int, connected: bool, plan: PersonalPlan, callback: CallbackUpdate | None
    ) -> None:
        action = None if callback is None else callback.data
        if callback is not None:
            await self._answerer.answer_callback(callback.callback_id)
        if action == "personal:setup":
            text = (
                "Подключение Envoy\n\n"
                "1. В Telegram откройте Настройки → Telegram для бизнеса → Чат-боты.\n"
                "2. Выберите этого бота и укажите чаты, где он сможет отвечать от вашего имени.\n"
                "3. Вернитесь сюда и проверьте подключение."
            )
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
            text = (
                "Envoy подключён\n\n"
                "Задайте время и место, затем отправьте /envoy в чате с собеседником. "
                "Решения о встрече будут приходить сюда.\n\n"
                f"Активных встреч одновременно: до {plan.active_meetings}. "
                "Чтобы остановить переговоры, отправьте /stop в том же чате."
            )
            button = InlineButton("Задать время и место", "personal:preferences", "primary")
        else:
            text = (
                "Envoy для ваших встреч\n\n"
                "Я согласую время и место с собеседником в Telegram. "
                "Вы выбираете удобные варианты и подтверждаете встречу.\n\n"
                "Для начала подключите Envoy к своему аккаунту Telegram."
            )
            button = InlineButton("Как подключить Envoy", "personal:setup", "primary")
        await self._sender.send_message(user_id, text, reply_markup=ReplyMarkup(((button,),)))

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
        await self._sender.send_message(chat_id, card.text, reply_markup=card.markup())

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
            await self._sender.send_message(
                callback.chat_id,
                f"Мандат версии {active.version} активирован. Новые сессии будут "
                "использовать его; уже начатые продолжат со своей версией.",
            )
