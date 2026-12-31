from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType

from envoy.domain.events import (
    ActionKind,
    ArbiterDecided,
    ChecklistOpened,
    Closed,
    CommitmentDone,
    Decided,
    Delivered,
    DepositChanged,
    Disclosed,
    DisputeOpened,
    Escalated,
    EscalationReason,
    IntentParsed,
    JournalEntryType,
    MandateAttested,
    Outcome,
    OwnerResolved,
    PartyRole,
    PeerMessage,
    SessionEvent,
    SessionOpened,
    entry_type_of,
)
from envoy.domain.intent import OffTopic, Propose, Unclear
from envoy.domain.offer import Offer


class SessionState(StrEnum):
    INIT = "INIT"
    NEGOTIATING = "NEGOTIATING"
    PENDING_OWNER = "PENDING_OWNER"
    AGREED = "AGREED"
    EXECUTING = "EXECUTING"
    CLOSED = "CLOSED"


TERMINAL = frozenset({SessionState.CLOSED})

TRANSITIONS: Mapping[SessionState, frozenset[JournalEntryType]] = MappingProxyType(
    {
        SessionState.INIT: frozenset({JournalEntryType.session_opened, JournalEntryType.closed}),
        SessionState.NEGOTIATING: frozenset(
            {
                JournalEntryType.deposit_changed,
                JournalEntryType.peer_message,
                JournalEntryType.mandate_attested,
                JournalEntryType.disclosed,
                JournalEntryType.intent_parsed,
                JournalEntryType.decided,
                JournalEntryType.escalated,
                JournalEntryType.delivered,
                JournalEntryType.closed,
            }
        ),
        SessionState.PENDING_OWNER: frozenset(
            {
                JournalEntryType.deposit_changed,
                JournalEntryType.peer_message,
                JournalEntryType.intent_parsed,
                JournalEntryType.owner_resolved,
                JournalEntryType.escalated,
                JournalEntryType.delivered,
                JournalEntryType.closed,
            }
        ),
        SessionState.AGREED: frozenset(
            {
                JournalEntryType.deposit_changed,
                JournalEntryType.peer_message,
                JournalEntryType.delivered,
                JournalEntryType.escalated,
                JournalEntryType.checklist_opened,
                JournalEntryType.closed,
            }
        ),
        SessionState.EXECUTING: frozenset(
            {
                JournalEntryType.dispute_opened,
                JournalEntryType.arbiter_decided,
                JournalEntryType.deposit_changed,
                JournalEntryType.peer_message,
                JournalEntryType.delivered,
                JournalEntryType.escalated,
                JournalEntryType.commitment_done,
                JournalEntryType.closed,
            }
        ),
        SessionState.CLOSED: frozenset({JournalEntryType.deposit_changed}),
    }
)


class IllegalTransition(ValueError):
    def __init__(self, state: SessionState, event_type: JournalEntryType) -> None:
        self.state = state
        self.event_type = event_type
        super().__init__(f"Event {event_type} is illegal in state {state}")


@dataclass(frozen=True)
class PendingEscalation:
    cause: int
    reason: EscalationReason
    expires_at: datetime | None
    kind: ActionKind | None
    offer: Offer | None


@dataclass(frozen=True)
class SessionView:
    state: SessionState = SessionState.INIT
    outcome: Outcome | None = None
    disclosed: bool = False
    round: int = 0
    last_incoming: Offer | None = None
    last_outgoing: Offer | None = None
    pending: PendingEscalation | None = None
    _undelivered: tuple[Decided, ...] = ()
    commitments_done: frozenset[tuple[PartyRole, int]] = frozenset()
    clarifications: int = 0
    partial: dict[str, str] = field(default_factory=dict)
    opened: SessionOpened | None = None
    title: str | None = None
    duration_minutes: int | None = None
    agreed: Offer | None = None
    checklist: tuple[str, ...] = ()
    last_decision: Decided | None = None
    history: tuple[Offer, ...] = field(default=())
    own_history: tuple[Offer, ...] = field(default=())

    @property
    def undelivered(self) -> tuple[Decided, ...]:
        if self.agreed is None:
            return self._undelivered
        return tuple(decision for decision in self._undelivered if decision.kind == "accept_offer")


def _illegal(view: SessionView, event: SessionEvent) -> IllegalTransition:
    return IllegalTransition(view.state, entry_type_of(event))


def apply(view: SessionView, event: SessionEvent) -> SessionView:
    if entry_type_of(event) not in TRANSITIONS[view.state]:
        raise _illegal(view, event)
    match event:
        case SessionOpened():
            return replace(view, state=SessionState.NEGOTIATING, opened=event, title=event.title)
        case (
            MandateAttested()
            | PeerMessage()
            | DepositChanged()
            | DisputeOpened()
            | ArbiterDecided()
        ):
            return view
        case Disclosed():
            return replace(view, disclosed=True)
        case IntentParsed():
            intent = event.intent
            if isinstance(intent, OffTopic):
                return view
            if view.pending is not None:
                # A new negotiating turn supersedes the pending decision without
                # recording a decision the owner never made.
                view = replace(view, state=SessionState.NEGOTIATING, pending=None)
            view = replace(
                view,
                title=(view.opened.title if view.opened else None) or event.title or view.title,
                duration_minutes=event.duration_minutes or view.duration_minutes,
            )
            if isinstance(intent, Unclear):
                progress = any(view.partial.get(k) != v for k, v in intent.partial.items())
                return replace(
                    view,
                    partial=intent.partial,
                    clarifications=0 if progress else view.clarifications + 1,
                )
            if isinstance(intent, Propose):
                return replace(
                    view,
                    last_incoming=intent.offer,
                    history=(*view.history, intent.offer),
                    clarifications=0,
                    partial={},
                )
            return replace(view, clarifications=0, partial={})
        case Decided():
            return _decided(view, event)
        case Escalated():
            return _escalated(view, event)
        case OwnerResolved():
            if view.pending is None or view.pending.cause != event.cause:
                raise _illegal(view, event)
            return replace(view, state=SessionState.NEGOTIATING, pending=None)
        case Delivered():
            for index, decision in enumerate(view._undelivered):
                if decision.cause == event.cause:
                    remaining = view._undelivered[:index] + view._undelivered[index + 1 :]
                    return replace(view, _undelivered=remaining)
            raise _illegal(view, event)
        case ChecklistOpened():
            return replace(view, state=SessionState.EXECUTING, checklist=event.items)
        case CommitmentDone():
            return replace(
                view, commitments_done=view.commitments_done | {(event.party, event.index)}
            )
        case Closed():
            if event.outcome is Outcome.agreed and (
                view.state is not SessionState.AGREED or view.agreed is None or view.undelivered
            ):
                raise _illegal(view, event)
            if event.outcome is Outcome.fulfilled and view.state is not SessionState.EXECUTING:
                raise _illegal(view, event)
            return replace(view, state=SessionState.CLOSED, outcome=event.outcome, pending=None)


def _decided(view: SessionView, event: Decided) -> SessionView:
    view = replace(view, last_decision=event)
    if event.verdict != "allow":
        return view
    view = replace(view, _undelivered=(*view._undelivered, event))
    match event.kind:
        case "send_offer":
            sent = view.own_history if event.offer is None else (*view.own_history, event.offer)
            return replace(view, round=view.round + 1, last_outgoing=event.offer, own_history=sent)
        case "accept_offer":
            return replace(view, state=SessionState.AGREED, agreed=event.offer)
        case _:
            return view


def _escalated(view: SessionView, event: Escalated) -> SessionView:
    if event.reason != "confirm_action":
        return view
    if view.state is not SessionState.NEGOTIATING:
        raise _illegal(view, event)
    decision = view.last_decision
    matched = decision is not None and decision.cause == event.cause
    return replace(
        view,
        state=SessionState.PENDING_OWNER,
        pending=PendingEscalation(
            cause=event.cause,
            reason=event.reason,
            expires_at=event.expires_at,
            kind=decision.kind if matched and decision is not None else None,
            offer=decision.offer if matched and decision is not None else None,
        ),
    )


def fold(events: Iterable[SessionEvent]) -> SessionView:
    view = SessionView()
    for event in events:
        view = apply(view, event)
    return view


def is_terminal(state: SessionState) -> bool:
    return state in TERMINAL
