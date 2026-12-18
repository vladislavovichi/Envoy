from dataclasses import replace
from datetime import datetime
from typing import Literal
from uuid import UUID

import structlog
from pydantic import BaseModel, Field

from envoy.app.execution_flow import ExecutionFlow
from envoy.app.meeting_bookings import meeting_interval
from envoy.app.meeting_details import offer_minutes
from envoy.app.ports import BusinessConnectionRepository, Job
from envoy.app.steps import SessionSteps
from envoy.domain.canonical import decode
from envoy.domain.offer import Offer
from envoy.domain.telegram import BusinessConnection, InlineButton, ReplyMarkup
from envoy.telegram.formatting import heading_entities
from envoy.telegram.ports import MessageEditor, SendRejected

logger = structlog.get_logger()


def decode_offer(encoded: str) -> Offer:
    return Offer(values=decode(bytes.fromhex(encoded)))


class MeetingRequest(BaseModel):
    connection: str
    initiator: int
    counterpart: int
    cause: int
    active_limit: int | None
    title: str | None = None


class MeetingChoice(BaseModel):
    offer: str
    required: tuple[int, ...]

    def terms(self) -> Offer:
        return decode_offer(self.offer)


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
    cards: dict[int, int] = Field(default_factory=dict)
    previous_offer: str | None = None
    choices: tuple[MeetingChoice, ...] = ()
    chooser: int | None = None
    recovery: Literal["dates", "place", "duration", "retry"] | None = None

    def terms(self) -> Offer:
        return decode_offer(self.offer)

    @property
    def review_deadline(self) -> datetime:
        interval = meeting_interval(self.terms())
        return min(self.deadline, interval[0]) if interval and not self.recovery else self.deadline

    @property
    def ready(self) -> bool:
        return (
            self.recovery is None
            and not self.choices
            and self.title is not None
            and set(self.required) <= set(self.approved)
        )


class SharedMeetingCards:
    def __init__(
        self,
        steps: SessionSteps,
        connections: BusinessConnectionRepository,
        execution: ExecutionFlow,
        miniapp_url: str | None,
    ) -> None:
        self._steps = steps
        self._connections = connections
        self._execution = execution
        self._miniapp_url = miniapp_url

    def _difference(self, previous: Offer, current: Offer) -> list[str]:
        lines = []
        old, new = previous.values.get("time"), current.values.get("time")
        if isinstance(old, datetime) and isinstance(new, datetime) and old != new:
            lines.append(
                f"Начало сдвинулось с {self._execution.meeting_moment(old)} "
                f"на {self._execution.meeting_moment(new)}."
            )
        old_place, new_place = previous.values.get("place"), current.values.get("place")
        if old_place != new_place:
            lines.append(f"Место изменилось с «{old_place}» на «{new_place}».")
        old_minutes, new_minutes = offer_minutes(previous), offer_minutes(current)
        if old_minutes != new_minutes:
            lines.append(f"Длительность изменилась с {old_minutes} на {new_minutes} мин.")
        return lines

    async def prompt(
        self,
        job: Job,
        agreement: MeetingAgreement,
        *,
        only: int | None = None,
        reopen_message_id: int | None = None,
    ) -> None:
        offer = agreement.terms()
        previous = decode_offer(agreement.previous_offer) if agreement.previous_offer else None
        for owner, other, connection_id in (
            (agreement.initiator, agreement.counterpart, agreement.connection),
            (agreement.counterpart, agreement.initiator, agreement.peer_connection),
        ):
            if only is not None and owner != only:
                continue
            connection = await self._connections.get(connection_id)
            if connection is None:
                continue
            needs_title = owner == agreement.initiator and agreement.title is None
            needs_answer = owner in agreement.required and owner not in agreement.approved
            heading = "Ждём собеседника"
            if agreement.ready:
                heading = "Проверяем доступность"
            elif agreement.recovery:
                heading = "Подбираем новое предложение"
            elif agreement.chooser == owner:
                heading = "Выберите новое время"
            elif agreement.chooser is None and (needs_title or needs_answer):
                heading = "Подтвердите встречу"
            lines = [self._execution.counterpart_card(offer, agreement.title, heading=heading)]
            deadline = self._execution.meeting_moment(agreement.review_deadline)
            lines.append(f"Подтвердите до {deadline}.")
            if previous is not None:
                lines.append(
                    "\n".join(["Предложение обновилось", *self._difference(previous, offer)])
                )
            buttons: list[tuple[InlineButton, ...]] = []
            callback = f"meeting:{other}:{agreement.revision}"
            if agreement.recovery:
                lines[0] = lines[0].replace("\n\n", "\n\nПрежний вариант\n", 1)
                notice, label = {
                    "dates": ("Общего свободного времени сейчас нет.", "Расширить даты"),
                    "place": (
                        "Общего места в действующих условиях сейчас нет.",
                        "Попробовать другое место",
                    ),
                    "duration": (
                        "Есть свободное время для более короткой встречи.",
                        "Сократить встречу",
                    ),
                    "retry": ("Не удалось проверить доступность участников.", "Проверить ещё раз"),
                }[agreement.recovery]
                lines.append(notice)
                if agreement.recovery in {"dates", "place"} and self._miniapp_url:
                    lines.append(
                        "Опубликуйте обновлённые условия, затем нажмите «Проверить ещё раз»."
                    )
                    buttons.append((InlineButton(label, web_app_url=self._miniapp_url),))
                    label = "Проверить ещё раз"
                buttons.append((InlineButton(label, f"{callback}:retry"),))
            elif agreement.choices and agreement.chooser == owner:
                for index, choice in enumerate(agreement.choices):
                    candidate = choice.terms()
                    start = candidate.values["time"]
                    assert isinstance(start, datetime)
                    lines.append(
                        "\n".join(
                            [
                                f"Вариант {index + 1} · {self._execution.meeting_moment(start)}",
                                *self._difference(offer, candidate),
                            ]
                        )
                    )
                    buttons.append(
                        (
                            InlineButton(
                                f"Выбрать вариант {index + 1}",
                                f"{callback}:pick:{index}",
                            ),
                        )
                    )
                buttons.append((InlineButton("Вернуться к предложению", f"{callback}:back"),))
            elif not agreement.choices and not agreement.ready:
                if needs_title:
                    lines.append("Назовите встречу")
                    buttons.append(
                        (InlineButton("Задать название", f"{callback}:name", "primary"),)
                    )
                if needs_answer:
                    buttons.extend(
                        (
                            (
                                InlineButton("Подтвердить", f"{callback}:keep", "success"),
                                InlineButton("Изменить длительность", f"{callback}:edit"),
                            ),
                            (
                                InlineButton("Другое время", f"{callback}:time"),
                                InlineButton("Другое место", f"{callback}:place"),
                            ),
                        )
                    )
            if not agreement.ready:
                buttons.append((InlineButton("Отменить встречу", f"{callback}:cancel", "danger"),))
            rich = all(button.web_app_url is None for row in buttons for button in row)
            markup = (
                ReplyMarkup(tuple(buttons), rich=rich, allow_fallback=False) if buttons else None
            )
            current_id = agreement.cards.get(owner)
            message_id = await self._write_card(
                connection,
                reopen_message_id or current_id,
                "\n\n".join(lines),
                markup,
            )
            if message_id is not None and message_id != current_id:
                if reopen_message_id and current_id:
                    await self._edit_card(
                        connection,
                        current_id,
                        "Текущее предложение открыто в другой карточке.",
                        None,
                    )
                agreement.cards[owner] = message_id
                await self._steps.scheduler.update_payload(
                    replace(job, payload=agreement.model_dump(mode="json"))
                )

    async def expire(self, agreement: MeetingAgreement) -> None:
        heading = "Время подтверждения встречи истекло."
        await self.finish(agreement, heading, notify=False)
        for connection_id in (agreement.connection, agreement.peer_connection):
            connection = await self._connections.get(connection_id)
            if connection is not None:
                title = f" Встреча «{agreement.title}»." if agreement.title else ""
                await self._send(connection, heading + title, None)

    async def finish(
        self, agreement: MeetingAgreement, heading: str, *, notify: bool = True
    ) -> None:
        for owner, connection_id in (
            (agreement.initiator, agreement.connection),
            (agreement.counterpart, agreement.peer_connection),
        ):
            connection = await self._connections.get(connection_id)
            if connection is not None and (notify or owner in agreement.cards):
                text = self._execution.counterpart_card(
                    agreement.terms(), agreement.title, heading=heading
                )
                await self._write_card(connection, agreement.cards.get(owner), text, None)

    async def _write_card(
        self,
        connection: BusinessConnection,
        message_id: int | None,
        text: str,
        markup: ReplyMarkup | None,
    ) -> int | None:
        if message_id is not None and await self._edit_card(connection, message_id, text, markup):
            return message_id
        return await self._send(connection, text, markup)

    async def _edit_card(
        self,
        connection: BusinessConnection,
        message_id: int,
        text: str,
        markup: ReplyMarkup | None,
    ) -> bool:
        sender = self._steps.sender
        if isinstance(sender, MessageEditor):
            try:
                await sender.edit_message(
                    connection.user_chat_id,
                    message_id,
                    text,
                    reply_markup=markup,
                    entities=heading_entities(text),
                )
                return True
            except SendRejected:
                logger.warning("shared_meeting_card_edit_failed")
        return False

    async def _send(
        self,
        connection: BusinessConnection,
        text: str,
        markup: ReplyMarkup | None,
    ) -> int | None:
        try:
            sent = await self._steps.sender.send_message(
                connection.user_chat_id,
                text,
                reply_markup=markup,
                entities=heading_entities(text),
            )
        except SendRejected:
            logger.warning("shared_meeting_owner_notice_failed")
            return None
        return sent.message_id
