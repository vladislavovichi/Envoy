import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from "react";
import { InvalidApiResponse } from "./api-validation";
import { t } from "./locale";
import { ApiError, type ApiClient, type Meeting } from "./api";
import { day, filterMeetings, meetingTimes, type Week } from "./meeting-dates";
import { filterAgenda } from "./filter-agenda";
import { MeetingAgenda, type ReminderStatus } from "./meeting-agenda";
import { Button, Icon, Modal } from "./ui";

export { filterMeetings, meetingTimes } from "./meeting-dates";

const periods = [["all", "meetings.all"], ["this", "meetings.this_week"], ["next", "meetings.next_week"]] as const;

function movePeriodFocus(event: KeyboardEvent<HTMLDivElement>) {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  const buttons = Array.from(event.currentTarget.querySelectorAll("button"));
  const index = buttons.findIndex(button => button === event.target);
  if (index === -1) return;
  let next: number;
  switch (event.key) {
    case "ArrowLeft": next = (index + buttons.length - 1) % buttons.length; break;
    case "ArrowRight": next = (index + 1) % buttons.length; break;
    case "Home": next = 0; break;
    case "End": next = buttons.length - 1; break;
    default: return;
  }
  event.preventDefault();
  buttons[next]?.focus();
}

export function Meetings({ api, edit, active }: { api: ApiClient; edit: () => void; active: boolean }) {
  const [agenda, setAgenda] = useState<{ events: Meeting[]; zone: string }>();
  const [reminders, setReminders] = useState<Map<string, ReminderStatus>>(() => new Map());
  const [week, setWeek] = useState<Week>("all");
  const [searchOpen, setSearchOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [remindersOnly, setRemindersOnly] = useState(false);
  const search = useRef<HTMLInputElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [message, setMessage] = useState("");
  const [cancellation, setCancellation] = useState("");
  const [loading, setLoading] = useState(false);
  const [writes, setWrites] = useState(0);
  const [pending, setPending] = useState<Meeting>();
  const [cancelOpen, setCancelOpen] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [cancelError, setCancelError] = useState("");
  const revision = useRef(0);
  const refresh = useRef<HTMLButtonElement>(null);
  const confirm = useRef<HTMLButtonElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const periodIndex = periods.findIndex(([key]) => key === week);
  const previousPeriod = useRef(periodIndex);
  const events = agenda?.events ?? [];
  const zone = agenda?.zone ?? "UTC";
  const [, setMinute] = useState(0);
  const now = new Date();
  const periodEvents = filterMeetings(events, zone, week, now);
  const matches = filterAgenda(periodEvents, query);
  const visibleEvents = remindersOnly ? matches.filter(event => event.reminder) : matches;
  const filtered = query.trim() || remindersOnly;
  function resetSearch() {
    setQuery("");
    setRemindersOnly(false);
    setSearchOpen(false);
    setCancellation("");
    trigger.current?.focus();
  }
  useLayoutEffect(() => {
    if (searchOpen) search.current?.focus();
  }, [searchOpen]);
  useEffect(() => {
    if (!active || !agenda) return;
    const timer = window.setInterval(() => setMinute(Math.floor(Date.now() / 60000)), 30000);
    return () => clearInterval(timer);
  }, [active, agenda]);
  const status = message || cancellation || (agenda ? t(filtered ? "meetings.result" : week === "all" ? "meetings.count" : "meetings.period_count", {
    count: visibleEvents.length, timezone: zone,
  }) : "");

  useLayoutEffect(() => {
    if (cancelOpen && cancelError && !cancelling) confirm.current?.focus({ preventScroll: true });
  }, [cancelOpen, cancelError, cancelling]);

  useLayoutEffect(() => {
    const direction = Math.sign(periodIndex - previousPeriod.current);
    previousPeriod.current = periodIndex;
    if (!direction || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const animation = list.current?.animate([
      { transform: `translateX(${direction * 12}px)`, opacity: .62 },
      { transform: "translateX(0)", opacity: 1 },
    ], { duration: 230, easing: "cubic-bezier(.2, .75, .25, 1)" });
    return () => animation?.cancel();
  }, [periodIndex]);

  async function load() {
    if (loading || writes || cancelOpen) return;
    const current = ++revision.current;
    setLoading(true);
    setCancellation("");
    setMessage(agenda ? "" : t("meetings.loading"));
    try {
      const { meetings, timezone } = await api.meetings();
      if (current !== revision.current) return;
      setReminders(new Map());
      setAgenda({ events: meetings, zone: timezone });
      setMessage("");
    } catch (error) {
      if (current !== revision.current) return;
      const code = error instanceof ApiError ? error.status : null;
      if (code === 401 || code === 403) {
        setAgenda(undefined);
        setSearchOpen(false);
        setQuery("");
        setRemindersOnly(false);
      }
      setMessage(code === 401 ? t("meetings.reopen") : code === 403 ? t("meetings.access_required")
        : error instanceof InvalidApiResponse ? error.message
        : agenda ? t("meetings.refresh_error") : t("meetings.load_error"));
    } finally {
      if (current === revision.current) setLoading(false);
    }
  }

  const reload = useRef(load);
  reload.current = load;
  useEffect(() => {
    if (!active) return;
    void reload.current();
    const visible = () => { if (!document.hidden) void reload.current(); };
    document.addEventListener("visibilitychange", visible);
    return () => document.removeEventListener("visibilitychange", visible);
  }, [active]);

  async function mutate<T>(action: () => Promise<T>): Promise<T> {
    revision.current++;
    setLoading(false);
    setWrites(count => count + 1);
    try { return await action(); }
    finally {
      setWrites(count => count - 1);
      setMessage("");
      setCancellation("");
    }
  }

  async function toggleReminder(event: Meeting): Promise<void> {
    setReminders(previous => new Map(previous).set(event.id, "pending"));
    const feedback = await setReminder(event);
    setReminders(previous => new Map(previous).set(event.id, feedback));
  }

  async function setReminder(event: Meeting) {
    let changes: Partial<Meeting>;
    let feedback: { text: string; error: boolean };
    try {
      const { reminder } = await mutate(() => api.setMeetingReminder(event.id, !event.reminder));
      changes = { reminder };
      feedback = { text: t(reminder ? "meetings.reminder_on" : "meetings.reminder_off"), error: false };
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 404)) {
        return { text: t("meetings.reminder_error"), error: true };
      }
      changes = { reminder: null, reminder_available: false };
      feedback = { text: t("meetings.reminder_unavailable"), error: true };
    }
    setAgenda(current => current && { ...current, events: current.events.map(meeting =>
      meeting.id === event.id ? { ...meeting, ...changes } : meeting) });
    return feedback;
  }

  async function cancel(event: Meeting) {
    setCancelling(true);
    setCancelError("");
    let result = t("meetings.cancelled");
    try {
      await mutate(() => api.cancelMeeting(event.id));
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 404)) {
        setCancelError(t("meetings.cancel_error"));
        return;
      }
      result = t("meetings.missing");
    } finally {
      setCancelling(false);
    }
    const remaining = visibleEvents.filter(meeting => meeting.id !== event.id);
    opener.current = null;
    setCancelOpen(false);
    setAgenda(current => current && { ...current, events: current.events.filter(meeting => meeting.id !== event.id) });
    setCancellation(t("meetings.remaining", { message: result, count: remaining.length }));
  }

  return <section className="content meetings-panel" hidden={!active}>
    <div className="agenda-title">
      <h1>{t("meetings.title")}</h1>
      <div className="agenda-actions">
        {agenda && <Button ref={trigger} className="agenda-refresh" aria-label={t("meetings.search")}
          aria-expanded={searchOpen} aria-controls="agenda-search"
          onClick={() => searchOpen ? resetSearch() : setSearchOpen(true)}><Icon name="search" /></Button>}
        <Button ref={refresh} className="agenda-refresh" aria-label={t("meetings.refresh")}
          aria-disabled={loading || writes > 0} data-refreshing={loading} onClick={() => void load()}>
          <Icon name="refresh" size={19} />
        </Button>
        <Button className="primary agenda-add" aria-label={t("meetings.set_meeting_terms")} onClick={edit}>
          <Icon name="tune" size={19} /><span>{t("meetings.set_terms")}</span>
        </Button>
      </div>
      <p className="muted" role="status">{status}</p>
      <span className="visually-hidden" role="status">{agenda && loading && t("meetings.loading")}</span>
    </div>
    {agenda && searchOpen && <div id="agenda-search" className="agenda-search" role="search"
      onKeyDown={event => {
        if (event.key !== "Escape" || event.nativeEvent.isComposing) return;
        event.preventDefault();
        if (query) { setQuery(""); setCancellation(""); search.current?.focus(); }
        else resetSearch();
      }}>
      <div className="search-field">
        <input ref={search} type="search" aria-label={t("meetings.search")} placeholder={t("meetings.placeholder")}
          autoComplete="off" value={query} onChange={event => { setQuery(event.target.value); setCancellation(""); }} />
        {query && <Button className="icon-button" aria-label={t("meetings.clear")}
          onClick={() => { setQuery(""); setCancellation(""); search.current?.focus(); }}>×</Button>}
      </div>
      <Button className="choice" aria-pressed={remindersOnly} onClick={() => {
        setRemindersOnly(!remindersOnly); setCancellation("");
      }}><Icon name="bell" size={16} />{t("meetings.only_reminders")}</Button>
      <Button className="text-button" onClick={resetSearch}>{t("common.close")}</Button>
    </div>}
    {agenda && <WeekFilter week={week} periodIndex={periodIndex} select={key => {
      if (week !== key) { setCancellation(""); setWeek(key); }
    }} />}
    <div className="agenda-layout" id="meeting-agenda" ref={list}>{agenda && <MeetingAgenda
      empty={t(!matches.length && query.trim() ? "meetings.none" : remindersOnly ? "meetings.no_reminders" : "meetings.empty")}
      events={visibleEvents} zone={zone} now={now} reminders={reminders} toggleReminder={toggleReminder}
      emptyAction={filtered || week !== "all"
        ? <Button className="secondary" onClick={() => {
          resetSearch(); setWeek("all");
        }}>{t("meetings.reset")}</Button>
        : <Button className="primary" onClick={edit}>{t("meetings.availability")}</Button>}
      cancel={(event, trigger) => { opener.current = trigger; setCancelError(""); setPending(event); setCancelOpen(true); }} />}
    </div>
    <Modal open={cancelOpen} busy={cancelling} focus="[data-keep]" onClose={() => {
      setCancelOpen(false);
      (opener.current ?? refresh.current)?.focus({ preventScroll: true });
      opener.current = null;
    }} className="confirmation meeting-confirmation" aria-labelledby="meeting-cancel-title"
      aria-describedby="meeting-cancel-details meeting-cancel-body">
      <div className="dialog-content">
        <h2 id="meeting-cancel-title">{t("meetings.cancel_title")}</h2>
        <p id="meeting-cancel-details">{pending && <>
          <strong>{pending.title || pending.place || t("meetings.default_title")}</strong><br />
          {`${day(pending.start, zone)} · ${meetingTimes(pending.start, pending.end, zone)}`}
        </>}</p>
        <p id="meeting-cancel-body">{t("meetings.cancel_body")}</p>
        <p className="feedback error" role="alert">{cancelError}</p>
        <div className="actions dialog-actions">
          <Button data-keep disabled={cancelling} onClick={() => setCancelOpen(false)}>{t("meetings.keep")}</Button>
          <Button ref={confirm} className="secondary error" disabled={cancelling} onClick={() => pending && void cancel(pending)}>
            {t("meetings.cancel")}
          </Button>
        </div>
      </div>
    </Modal>
  </section>;
}

function WeekFilter({ week, periodIndex, select }: { week: Week; periodIndex: number; select: (key: Week) => void }) {
  const gesture = useRef<{ id: number; x: number; y: number; dragging: boolean } | null>(null);
  const [preview, setPreview] = useState<number | null>(null);

  function start(event: PointerEvent<HTMLDivElement>) {
    if (event.pointerType === "mouse") return;
    if (!event.isPrimary) {
      gesture.current = null;
      setPreview(null);
      return;
    }
    gesture.current = { id: event.pointerId, x: event.clientX, y: event.clientY, dragging: false };
  }

  function position(event: PointerEvent<HTMLDivElement>) {
    const group = event.currentTarget;
    const inset = group.querySelector("button")!.offsetLeft;
    const width = (group.clientWidth - 2 * inset) / periods.length;
    const offset = (event.clientX - group.getBoundingClientRect().left - group.clientLeft - inset) / width - .5;
    return Math.max(0, Math.min(periods.length - 1, offset));
  }

  function move(event: PointerEvent<HTMLDivElement>) {
    const touch = gesture.current;
    if (touch?.id !== event.pointerId) return;
    if (!touch.dragging) {
      const dx = Math.abs(event.clientX - touch.x);
      const dy = Math.abs(event.clientY - touch.y);
      if (Math.max(dx, dy) < 8) return;
      if (dy >= dx) {
        gesture.current = null;
        return;
      }
      // Capture on the group so release cannot click the original button.
      event.currentTarget.setPointerCapture(event.pointerId);
      touch.dragging = true;
    }
    setPreview(position(event));
  }

  function finish(event: PointerEvent<HTMLDivElement>) {
    const touch = gesture.current;
    if (touch?.id !== event.pointerId) return;
    gesture.current = null;
    setPreview(null);
    if (event.type !== "pointerup") return;
    // A fling can suppress the next synthetic click. Handle touch release
    // directly, but only allow a tap to activate its original button.
    const button = event.target instanceof HTMLButtonElement ? event.target : null;
    const target = touch.dragging ? event.currentTarget : button;
    if (!target) return;
    const { left, right, top, bottom } = target.getBoundingClientRect();
    if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) return;
    select(periods[Math.round(position(event))]![0]);
  }

  return (
    <div className="week-filter" role="group" aria-label={t("meetings.period")} data-dragging={preview !== null} onKeyDown={movePeriodFocus}
      onPointerDown={start} onPointerMove={move} onPointerUp={finish} onPointerCancel={finish}
      onLostPointerCapture={event => { if (event.target === event.currentTarget) finish(event); }}
      style={{ "--period-position": periodIndex, "--preview": preview } as CSSProperties}>
      {periods.map(([key, label]) =>
        <Button key={key} className="text-button" aria-controls="meeting-agenda" aria-pressed={week === key}
          onClick={() => select(key)}>{t(label)}</Button>)}
    </div>
  );
}
