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
from envoy.locale import tr
from envoy.mandate.schema import DatetimeIssue, Mandate
from envoy.security.widget_projection import Dashboard, EscalationCard, SummaryRow

ISSUE_LABELS = {
    "time": tr("renderer.label_time"),
    "end": tr("renderer.label_end"),
    "duration": tr("renderer.label_duration"),
    "place": tr("renderer.label_place"),
    "deadline": tr("renderer.label_deadline"),
    "format": tr("renderer.label_format"),
}
REPLY_PERMISSION = tr("renderer.reply_permission")
REASON_TEXT = {
    "calendar_conflict": tr("renderer.reason_calendar_conflict"),
    "meeting_time_passed": tr("renderer.reason_time_passed"),
    "calendar_unavailable": tr("renderer.reason_calendar_unavailable"),
    "confirm_action": tr("renderer.reason_confirmation"),
    "reply_window_closed": tr("renderer.reason_reply_window"),
    "translator_failed": tr("renderer.reason_translation"),
    "counterpart_unclear": tr("renderer.reason_unclear"),
}
COUNTEROFFER_TEXT = {
    "counter_time": tr("renderer.counter_time"),
    "counter_place": tr("renderer.counter_place"),
    "counter_time_and_place": tr("renderer.counter_both"),
}

STATUS_TEXT = {
    "counterpart": tr("renderer.status_counterpart"),
    "owner": tr("renderer.status_owner"),
    "agreed": tr("renderer.status_agreed"),
    "fulfilled": tr("renderer.status_fulfilled"),
    "rejected": tr("renderer.status_rejected"),
    "expired": tr("renderer.status_expired"),
}
OUTCOME_TEXT = {
    "approved": tr("renderer.outcome_approved"),
    "declined": tr("renderer.outcome_declined"),
    "timeout": tr("renderer.outcome_timeout"),
    "superseded": tr("renderer.outcome_superseded"),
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
                moment = datetime.fromisoformat(value)
                return self._value(moment) if moment.tzinfo is not None else value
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
        heading = tr("renderer.counter_heading") if explanation else tr("renderer.offer_heading")
        terms = self.terms(offer.values)
        if "time" in offer.values:
            terms = tr("meeting.details_with_timezone", text=terms, key=self._zone.key)
        parts = [heading, explanation, terms, tr("renderer.offer_question")]
        return "\n\n".join(part for part in parts if part)

    def accept(self, offer: Offer) -> str:
        return tr("renderer.accepted", values=self.terms(offer.values))

    def clarification(self, missing: Sequence[str], *, partial_time: str | None = None) -> str:
        fields = set(missing)
        if partial_time is not None and fields == {"place"}:
            return tr(
                "renderer.ask_place_after_time",
                time=self._term(ISSUE_LABELS["time"], self._value(partial_time)),
            )
        if partial_time is not None and "time" in fields and fields <= {"time", "place"}:
            include_place = "place" in fields
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", partial_time):
                return tr("renderer.ask_hour_and_place" if include_place else "renderer.ask_hour")
            if re.fullmatch(r"\d{1,2}:\d{2}", partial_time):
                return tr("renderer.ask_date_and_place" if include_place else "renderer.ask_date")
        if fields == {"time", "place"}:
            return tr("renderer.ask_time_and_place")
        if fields == {"time", "place", "duration"}:
            return tr("renderer.ask_time_place_duration")
        if fields == {"end"}:
            return tr("renderer.ask_end")
        if fields == {"duration"}:
            return tr("renderer.ask_duration")
        if missing:
            names = ", ".join(ISSUE_LABELS.get(issue, issue) for issue in missing)
            return tr("renderer.clarify_terms", names=names)
        return tr("renderer.clarify_choice")

    def rejection(self, reason: str | None) -> str:
        if reason == "counterpart_rejected":
            return tr("renderer.stopped")
        if reason in {"round_limit", "no_new_offer", "no_feasible_offer"}:
            return tr("renderer.no_options")
        return tr("renderer.rejected")

    def disclosure(self, owner_name: str, agent_name: str) -> str:
        return tr("renderer.disclosure", agent_name=agent_name, owner_name=owner_name)

    def reminder(self, offer: Offer) -> str:
        text = tr("renderer.reminder", values=self.terms(offer.values))
        return tr("meeting.details_with_timezone", text=text, key=self._zone.key)

    def deal_summary(self, offer: Offer) -> str:
        return tr("renderer.deal_summary", values=self.terms(offer.values))

    def owner_notice(self, reason: str, link: str | None = None) -> str:
        text = f"Envoy: {REASON_TEXT.get(reason, reason)}."
        return text if link is None else f"{text}\n{link}"

    def mandate_draft(self, mandate: Mandate, draft_id: MandateId) -> RenderedCard:
        lines = [tr("renderer.terms_heading"), ""]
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
            lines.append(self._term(tr("renderer.terms_exclusions"), ", ".join(excluded)))
        lines.append(self._term(tr("renderer.terms_round_limit"), str(mandate.limits.max_rounds)))
        confirm = "accept_deal" in mandate.escalation.always
        lines.extend(
            (
                "",
                (tr("renderer.terms_manual") if confirm else tr("renderer.terms_automatic")),
                tr("renderer.terms_review"),
            )
        )
        return RenderedCard(
            "\n".join(lines),
            (
                (
                    InlineButton(
                        tr("renderer.terms_save"), f"mandate_confirm:{draft_id}", "primary"
                    ),
                ),
                (InlineButton(tr("renderer.cancel"), f"mandate_cancel:{draft_id}"),),
            ),
        )

    def escalation(self, view_projection: Mapping[str, JsonValue], cause: int) -> RenderedCard:
        offer = view_projection.get("offer")
        terms = self.terms(offer) if isinstance(offer, dict) else "—"
        reason = str(view_projection.get("reason", ""))
        return RenderedCard(
            tr(
                "renderer.escalation",
                terms=terms,
                value=REASON_TEXT.get(reason, reason).capitalize(),
            ),
            (
                (
                    InlineButton(tr("common.approve"), f"approve:{cause}", "success"),
                    InlineButton(tr("common.decline"), f"decline:{cause}", "danger"),
                ),
            ),
        )

    def owner_escalation(self, card: EscalationCard) -> RenderedCard:
        terms = "\n".join(self._term(row.name, row.ours or "—") for row in card.issues) or "—"
        text = tr("renderer.confirm_heading", terms=terms)
        if card.explanation:
            text += "\n\n" + tr("renderer.explanation_block", explanation=card.explanation)
        if card.outcome != "pending":
            return RenderedCard(
                tr("renderer.outcome", text=text, outcome=OUTCOME_TEXT[card.outcome])
            )
        return RenderedCard(
            tr("renderer.confirm_deadline", text=text, expires_at=self._moment(card.expires_at)),
            (
                (InlineButton(tr("renderer.confirm"), f"approve:{card.cause}", "success"),),
                (InlineButton(tr("renderer.decline_meeting"), f"decline:{card.cause}"),),
            ),
        )

    def owner_dashboard(self, card: Dashboard) -> str:
        lines = [
            tr(
                "renderer.dashboard",
                round=card.round,
                max_rounds=card.max_rounds,
                reason=STATUS_TEXT.get(card.status, card.status),
            )
        ]
        for row in card.issues:
            lines.append(
                tr(
                    "renderer.dashboard_row",
                    name=row.name,
                    ours=row.ours or "—",
                    theirs=row.theirs or "—",
                )
            )
        if card.explanation:
            lines.append(tr("renderer.explanation_block", explanation=card.explanation))
        if card.proximity is not None:
            lines.append(tr("renderer.proximity", proximity=card.proximity))
        if card.verified is not None:
            lines.append(
                tr("renderer.journal_verified")
                if card.verified
                else tr("renderer.journal_unverified")
            )
        return "\n".join(lines)

    def summary_row(self, row: SummaryRow) -> str:
        line = f"• {row.label} — {STATUS_TEXT.get(row.status, row.status)}"
        return line if row.topic_url is None else f"{line} — {row.topic_url}"

    def owner_summary(self, day: date, rows: tuple[SummaryRow, ...], total: int) -> str:
        head = tr("renderer.daily_summary", date=day.strftime("%d.%m.%Y"), total=total)
        return "\n".join([head, *(self.summary_row(row) for row in rows)])
