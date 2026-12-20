import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol
from zoneinfo import ZoneInfo

from pydantic import JsonValue

from envoy.domain.ids import MandateId
from envoy.domain.offer import IssueValue, Offer
from envoy.domain.telegram import InlineButton, ReplyMarkup
from envoy.mandate.schema import DatetimeIssue, Mandate
from envoy.security.widget_projection import Dashboard, EscalationCard, SummaryRow

ISSUE_LABELS = {
    "time": "время",
    "end": "окончание",
    "place": "место",
    "deadline": "срок",
    "format": "формат",
}
REPLY_PERMISSION = (
    "В настройках Telegram для бизнеса откройте «Чат-боты» → Envoy и разрешите боту отвечать."
)
REASON_TEXT = {
    "calendar_conflict": "выбранное время уже занято",
    "meeting_time_passed": "время встречи уже прошло. Укажите новое время и снова отправьте /envoy",
    "calendar_unavailable": (
        "не удалось проверить Яндекс Календарь. Проверьте подключение в настройках"
    ),
    "confirm_action": "ждём вашего подтверждения",
    "reply_window_closed": (
        "не удалось отправить ответ. Попросите собеседника прислать новое "
        "сообщение и проверьте разрешение отвечать в настройках Telegram для бизнеса"
    ),
    "translator_failed": "не удалось разобрать сообщение собеседника",
    "counterpart_unclear": "собеседник трижды ответил без уточнения условий",
}
COUNTEROFFER_TEXT = {
    "counter_time": "Предложенное время не подходит.",
    "counter_place": "Предложенное место не подходит.",
    "counter_time_and_place": "Предложенные время и место не подходят.",
}

STATUS_TEXT = {
    "counterpart": "ждёт ответа собеседника",
    "owner": "ждёт вашего решения",
    "agreed": "согласовано",
    "fulfilled": "встреча состоялась",
    "rejected": "без договорённости",
    "expired": "срок согласования истёк",
}
OUTCOME_TEXT = {
    "approved": "одобрено",
    "declined": "отклонено",
    "timeout": "срок подтверждения истёк",
}

type Button = InlineButton


@dataclass(frozen=True)
class RenderedCard:
    text: str
    buttons: tuple[tuple[Button, ...], ...] = ()

    def markup(self) -> ReplyMarkup | None:
        if not self.buttons:
            return None
        rich = all(button.web_app_url is None for row in self.buttons for button in row)
        return ReplyMarkup(self.buttons, rich=rich)


class MessageRenderer(Protocol):
    def offer(self, offer: Offer, *, reason: str | None = None) -> str: ...
    def accept(self, offer: Offer) -> str: ...
    def clarification(self, missing: Sequence[str], *, partial_time: str | None = None) -> str: ...
    def rejection(self, reason: str | None) -> str: ...
    def disclosure(self, owner_name: str, agent_name: str) -> str: ...
    def deal_summary(self, offer: Offer) -> str: ...
    def reminder(self, offer: Offer) -> str: ...
    def owner_notice(self, reason: str, link: str | None = None) -> str: ...


class CardRenderer(Protocol):
    def mandate_draft(self, mandate: Mandate, draft_id: MandateId) -> RenderedCard: ...
    def escalation(self, view_projection: Mapping[str, JsonValue], cause: int) -> RenderedCard: ...


class TemplateRenderer:
    def __init__(self, timezone: str) -> None:
        self._zone = ZoneInfo(timezone)

    def _value(self, value: IssueValue | JsonValue) -> str:
        if isinstance(value, datetime):
            return value.astimezone(self._zone).strftime("%d.%m.%Y %H:%M")
        if isinstance(value, str):
            try:
                return self._value(datetime.fromisoformat(value))
            except ValueError:
                return value
        return str(value)

    def value(self, value: JsonValue) -> str:
        return self._value(value)

    def _moment(self, value: datetime) -> str:
        return value.astimezone(self._zone).strftime("%d.%m.%Y %H:%M")

    def terms(self, values: Mapping[str, IssueValue | JsonValue]) -> str:
        return (
            "\n".join(
                self._term(ISSUE_LABELS.get(issue, issue), self._value(values[issue]))
                for issue in (*ISSUE_LABELS, *sorted(values.keys() - ISSUE_LABELS.keys()))
                if issue in values
            )
            or "—"
        )

    @staticmethod
    def _term(label: str, value: str) -> str:
        return f"{label[:1].upper()}{label[1:]} — {' '.join(value.split())}"

    def offer(self, offer: Offer, *, reason: str | None = None) -> str:
        explanation = COUNTEROFFER_TEXT.get(reason, "") if reason is not None else ""
        heading = "Предлагаю другой вариант" if explanation else "Предлагаю встретиться"
        parts = [heading, explanation, self.terms(offer.values), "Вам подходит?"]
        return "\n\n".join(part for part in parts if part)

    def accept(self, offer: Offer) -> str:
        return f"Договорились о встрече\n\n{self.terms(offer.values)}"

    def clarification(self, missing: Sequence[str], *, partial_time: str | None = None) -> str:
        fields = set(missing)
        if partial_time is not None and fields == {"place"}:
            return (
                f"{self._term('время', self._value(partial_time))}\n\nГде вам удобно встретиться?"
            )
        if partial_time is not None and "time" in fields and fields <= {"time", "place"}:
            where = " и где" if "place" in fields else ""
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", partial_time):
                return f"Во сколько{where} вам удобно встретиться?"
            if re.fullmatch(r"\d{1,2}:\d{2}", partial_time):
                return f"В какой день{where} вам удобно встретиться?"
        if fields == {"time", "place"}:
            return "Когда и где вам удобно встретиться?"
        if fields == {"time", "place", "duration"}:
            return "Когда и где вам удобно встретиться? Сколько времени выделить на встречу?"
        if fields == {"duration"}:
            return "Сколько времени выделить на встречу? Например, 45 минут."
        if missing:
            names = ", ".join(ISSUE_LABELS.get(issue, issue) for issue in missing)
            return f"Уточните, пожалуйста, {names} встречи."
        return "Какой вариант вам подходит?"

    def rejection(self, reason: str | None) -> str:
        return "В этот раз согласовать встречу не удалось. Спасибо, что обсудили варианты."

    def disclosure(self, owner_name: str, agent_name: str) -> str:
        return (
            f"Здравствуйте! Я {agent_name}, ИИ-агент {owner_name}. "
            "Помогу договориться о времени и месте. "
            "Владелец подтвердит итог."
        )

    def reminder(self, offer: Offer) -> str:
        return f"Напоминание о встрече\n\n{self.terms(offer.values)}"

    def deal_summary(self, offer: Offer) -> str:
        return f"Встреча согласована\n\n{self.terms(offer.values)}"

    def owner_notice(self, reason: str, link: str | None = None) -> str:
        text = f"Envoy: {REASON_TEXT.get(reason, reason)}."
        return text if link is None else f"{text}\n{link}"

    def mandate_draft(self, mandate: Mandate, draft_id: MandateId) -> RenderedCard:
        lines = ["Условия встречи", ""]
        for issue in mandate.issues:
            if isinstance(issue, DatetimeIssue) and issue.ends:
                values = ", ".join(
                    (
                        self._value(start)
                        if end is None
                        else f"{self._value(start)} — {self._value(end)}"
                    )
                    for start, end in issue.end_times().items()
                )
            else:
                values = ", ".join(self._value(value) for value in issue.values())
            lines.append(self._term(ISSUE_LABELS.get(issue.id, issue.id), values))
        excluded: list[str] = []
        for predicate in mandate.hard_constraints:
            if predicate.kind == "cmp" and predicate.op == "not_in":
                if isinstance(predicate.value, tuple):
                    excluded += [str(item) for item in predicate.value]
        if excluded:
            lines.append(self._term("Исключить", ", ".join(excluded)))
        lines.append(self._term("Лимит раундов", str(mandate.limits.max_rounds)))
        confirm = "accept_deal" in mandate.escalation.always
        lines.extend(
            (
                "",
                (
                    "Envoy попросит вас подтвердить встречу."
                    if confirm
                    else "Envoy сможет подтвердить встречу по этим условиям."
                ),
                "Проверьте время и место перед сохранением.",
            )
        )
        return RenderedCard(
            "\n".join(lines),
            (
                (InlineButton("Сохранить условия", f"mandate_confirm:{draft_id}", "primary"),),
                (InlineButton("Отменить", f"mandate_cancel:{draft_id}"),),
            ),
        )

    def escalation(self, view_projection: Mapping[str, JsonValue], cause: int) -> RenderedCard:
        offer = view_projection.get("offer")
        terms = self.terms(offer) if isinstance(offer, dict) else "—"
        reason = str(view_projection.get("reason", ""))
        return RenderedCard(
            f"Требуется ваше решение\n\n{terms}\n\n{REASON_TEXT.get(reason, reason).capitalize()}.",
            (
                (
                    InlineButton("Одобрить", f"approve:{cause}", "success"),
                    InlineButton("Отклонить", f"decline:{cause}", "danger"),
                ),
            ),
        )

    def owner_escalation(self, card: EscalationCard) -> RenderedCard:
        terms = "\n".join(self._term(row.name, row.ours or "—") for row in card.issues) or "—"
        text = f"Подтверждение встречи\n\n{terms}"
        if card.outcome != "pending":
            return RenderedCard(f"{text}\n\nИтог — {OUTCOME_TEXT[card.outcome]}.")
        return RenderedCard(
            f"{text}\n\nПодтвердите до {self._moment(card.expires_at)}.",
            (
                (InlineButton("Подтвердить встречу", f"approve:{card.cause}", "success"),),
                (InlineButton("Отказаться", f"decline:{card.cause}"),),
            ),
        )

    def owner_dashboard(self, card: Dashboard) -> str:
        lines = [
            f"Ход переговоров\n\nРаунд {card.round} из {card.max_rounds} · "
            f"{STATUS_TEXT.get(card.status, card.status)}."
        ]
        for row in card.issues:
            lines.append(f"• {row.name}: вы — {row.ours or '—'}, собеседник — {row.theirs or '—'}")
        if card.proximity is not None:
            lines.append(f"Совпадение условий: {card.proximity}%")
        if card.verified is not None:
            lines.append(
                "Журнал проверен."
                if card.verified
                else "Не удалось подтвердить целостность журнала."
            )
        return "\n".join(lines)

    def summary_row(self, row: SummaryRow) -> str:
        line = f"• {row.label} — {STATUS_TEXT.get(row.status, row.status)}"
        return line if row.topic_url is None else f"{line} — {row.topic_url}"

    def owner_summary(self, day: date, rows: tuple[SummaryRow, ...], total: int) -> str:
        head = f"Встречи за {day.strftime('%d.%m.%Y')}\n\nАктивных встреч — {total}"
        return "\n".join([head, *(self.summary_row(row) for row in rows)])
