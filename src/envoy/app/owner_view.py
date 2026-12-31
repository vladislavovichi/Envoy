from dataclasses import replace
from datetime import date, datetime
from typing import Protocol

import structlog

from envoy.app.meeting_details import (
    meeting_decision_explanation,
    offer_minutes,
    with_meeting_duration,
)
from envoy.app.ports import OwnerTarget, OwnerViewStore, SessionRecord, WidgetRef
from envoy.app.renderer import ISSUE_LABELS, TemplateRenderer
from envoy.app.steps import SessionContext
from envoy.domain.events import Closed, Decided, Escalated, IntentParsed, Outcome, OwnerResolved
from envoy.domain.ids import SessionId
from envoy.domain.intent import OutsideOptions, Propose
from envoy.domain.offer import Offer
from envoy.domain.telegram import ReplyMarkup, TextEntity
from envoy.locale import tr
from envoy.mandate.compiler import compile_mandate
from envoy.security.widget_projection import (
    CardOutcome,
    Dashboard,
    EscalationCard,
    SummaryRow,
    WidgetProjection,
)
from envoy.telegram.formatting import heading_entities
from envoy.telegram.ports import MessageEditor, MessageSender, SendRejected

logger = structlog.get_logger()
TEXT_LIMIT = 4096
TEXT_VERSION = 0


class OwnerView(Protocol):
    async def dashboard(self, target: OwnerTarget, session: SessionId, card: Dashboard) -> None: ...
    async def escalation(
        self, target: OwnerTarget, session: SessionId, card: EscalationCard
    ) -> None: ...
    async def summary(
        self, target: OwnerTarget, day: date, rows: tuple[SummaryRow, ...]
    ) -> None: ...


def target_for(record: SessionRecord) -> OwnerTarget:
    return OwnerTarget(record.owner_id, record.owner_chat_id, record.owner_chat_id, record.topic_id)


def split_text(text: str, limit: int = TEXT_LIMIT) -> list[str]:
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = line if not current else f"{current}\n{line}"
        if len(candidate) > limit:
            chunks.append(current)
            candidate = line
        current = candidate
    if current or not chunks:
        chunks.append(current)
    return chunks


class TextOwnerView:
    def __init__(
        self, sender: MessageSender, renderer: TemplateRenderer, store: OwnerViewStore
    ) -> None:
        self._sender = sender
        self._renderer = renderer
        self._store = store

    @property
    def renderer(self) -> TemplateRenderer:
        return self._renderer

    async def _send(
        self,
        target: OwnerTarget,
        text: str,
        markup: ReplyMarkup | None,
        thread_id: int | None,
        entities: tuple[TextEntity, ...],
    ) -> int:
        try:
            message = await self._sender.send_message(
                target.chat_id, text, reply_markup=markup, thread_id=thread_id, entities=entities
            )
        except SendRejected:
            if thread_id is None:
                raise
            logger.warning("owner_topic_unavailable", chat=target.chat_id)
            return await self._send(target, text, markup, None, entities)
        return message.message_id

    async def deliver(
        self, target: OwnerTarget, text: str, markup: ReplyMarkup | None = None
    ) -> int | None:
        chunks = split_text(text)
        message_id: int | None = None
        try:
            for index, chunk in enumerate(chunks):
                last = index == len(chunks) - 1
                message_id = await self._send(
                    target,
                    chunk,
                    markup if last else None,
                    target.thread_id,
                    heading_entities(chunk) if index == 0 else (),
                )
        except SendRejected:
            logger.warning("owner_notify_failed", chat=target.chat_id)
            return None
        return message_id

    async def dashboard(self, target: OwnerTarget, session: SessionId, card: Dashboard) -> None:
        return None

    async def escalation(
        self, target: OwnerTarget, session: SessionId, card: EscalationCard
    ) -> None:
        if card.outcome == "superseded":
            ref = await self._store.get_escalation(session, card.cause)
            if ref is not None and ref.version == TEXT_VERSION and ref.revision < card.revision:
                text = self._renderer.owner_escalation(card).text
                if isinstance(self._sender, MessageEditor):
                    try:
                        await self._sender.edit_message(
                            ref.chat_id, ref.message_id, split_text(text)[-1], reply_markup=None
                        )
                    except SendRejected:
                        await self.deliver(target, text)
                else:
                    await self.deliver(target, text)
                await self._store.put_escalation(
                    session, card.cause, replace(ref, revision=card.revision)
                )
            return
        if card.outcome != "pending":
            return
        if await self._store.get_escalation(session, card.cause) is not None:
            return
        rendered = self._renderer.owner_escalation(card)
        message_id = await self.deliver(target, rendered.text, rendered.markup())
        if message_id is not None:
            await self._store.put_escalation(
                session,
                card.cause,
                WidgetRef(target.chat_id, message_id, TEXT_VERSION, card.revision),
            )

    async def summary(self, target: OwnerTarget, day: date, rows: tuple[SummaryRow, ...]) -> None:
        await self.deliver(target, self._renderer.owner_summary(day, rows, len(rows)))


def owner_decision_explanation(ctx: SessionContext, decision: Decided | None) -> str | None:
    if (
        ctx.stored.mandate.template != "meeting"
        or decision is None
        or decision.offer is None
        or decision.verdict == "deny"
        or decision.kind not in {"send_offer", "accept_offer"}
    ):
        return None
    offer = decision.offer
    parsed = ctx.find(IntentParsed, decision.cause)
    requested = (
        parsed.intent.offer
        if parsed is not None and isinstance(parsed.intent, (Propose, OutsideOptions))
        else None
    )
    mandate = ctx.stored.mandate
    minutes = offer_minutes(offer)
    if minutes is not None:
        starts = tuple(
            start
            for candidate in (offer, requested)
            if candidate is not None and isinstance(start := candidate.values.get("time"), datetime)
        )
        mandate = with_meeting_duration(mandate, minutes, starts=starts)
    compiled = compile_mandate(mandate)
    reason = meeting_decision_explanation(compiled, offer, accepted=decision.kind == "accept_offer")
    if reason is None:
        return None
    if requested is None:
        return reason
    if decision.kind == "send_offer":
        if not compiled.constraints.is_feasible(requested):
            reason += " " + tr("renderer.decision_outside")
        elif compiled.utility.value(requested) < compiled.reservation:
            reason += " " + tr("renderer.decision_below")
        else:
            reason += " " + tr("renderer.decision_availability")
    kept = []
    if "time" in requested.values and all(
        offer.values.get(key) == requested.values[key]
        for key in ("time", "end")
        if key in requested.values
    ):
        kept.append(ISSUE_LABELS["time"])
    if "place" in requested.values and offer.values.get("place") == requested.values["place"]:
        kept.append(ISSUE_LABELS["place"])
    if kept:
        reason += " " + tr("renderer.decision_kept", terms=", ".join(kept))
    return reason


class OwnerPresenter:
    def __init__(self, view: OwnerView, renderer: TemplateRenderer) -> None:
        self._view = view
        self._projection = WidgetProjection(renderer.value, ISSUE_LABELS)

    @property
    def projection(self) -> WidgetProjection:
        return self._projection

    def dashboard(self, ctx: SessionContext) -> Dashboard:
        card = self._projection.dashboard(
            revision=len(ctx.events),
            view=ctx.view,
            max_rounds=ctx.stored.mandate.limits.max_rounds,
            issues=[issue.id for issue in ctx.compiled.grid.issues],
        )

        return replace(card, explanation=owner_decision_explanation(ctx, ctx.view.last_decision))

    def escalations(self, ctx: SessionContext) -> list[EscalationCard]:
        cards: list[EscalationCard] = []
        theirs: Offer | None = None
        for index, event in enumerate(ctx.events):
            if isinstance(event, IntentParsed) and isinstance(event.intent, Propose):
                theirs = event.intent.offer
            if not (isinstance(event, Escalated) and event.reason == "confirm_action"):
                continue
            if event.expires_at is None:
                continue
            outcome, revision = self._outcome(ctx, event.cause, index)
            decided = ctx.find(Decided, event.cause)
            cards.append(
                replace(
                    self._projection.escalation(
                        revision=revision,
                        cause=event.cause,
                        expires_at=event.expires_at,
                        offer=None if decided is None else decided.offer,
                        theirs=theirs,
                        outcome=outcome,
                    ),
                    explanation=(
                        None
                        if outcome == "superseded"
                        else owner_decision_explanation(ctx, decided)
                    ),
                )
            )
        return cards

    @staticmethod
    def _outcome(ctx: SessionContext, cause: int, start: int) -> tuple[CardOutcome, int]:
        for index in range(start + 1, len(ctx.events)):
            event = ctx.events[index]
            if isinstance(event, OwnerResolved) and event.cause == cause:
                return event.resolution, index + 1
            if isinstance(event, IntentParsed):
                return "superseded", index + 1
            if isinstance(event, Closed):
                outcome: CardOutcome = "timeout" if event.outcome is Outcome.expired else "declined"
                return outcome, index + 1
        return "pending", start + 1

    async def refresh(self, ctx: SessionContext) -> None:
        record = ctx.record
        target = target_for(record)
        try:
            await self._view.dashboard(target, record.id, self.dashboard(ctx))
            for card in self.escalations(ctx):
                await self._view.escalation(target, record.id, card)
        except Exception:
            logger.exception("owner_view_failed", sid=str(record.id))
