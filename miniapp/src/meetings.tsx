import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import { InvalidApiResponse } from "./api-validation";
import { t } from "./locale";
import { ApiError, type ApiClient, type Meeting } from "./api";
import { day, filterMeetings, meetingTimes, type Week } from "./meeting-dates";
import { MeetingAgenda } from "./meeting-agenda";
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
  const [week, setWeek] = useState<Week>("all");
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
  const now = new Date();
  const visibleEvents = filterMeetings(events, zone, week, now);
  const status = message || cancellation || (agenda ? t(week === "all" ? "meetings.count" : "meetings.period_count", {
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
      setAgenda({ events: meetings, zone: timezone });
      setMessage("");
    } catch (error) {
      if (current !== revision.current) return;
      const code = error instanceof ApiError ? error.status : null;
      if (code === 401 || code === 403) setAgenda(undefined);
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
    <div className="week-filter" role="group" aria-label={t("meetings.period")} hidden={!agenda} onKeyDown={movePeriodFocus}
      style={{ "--period-position": periodIndex } as CSSProperties}>
      {periods.map(([key, label]) =>
        <Button key={key} className="text-button" aria-controls="meeting-agenda" aria-pressed={week === key}
          onClick={() => { if (week !== key) { setCancellation(""); setWeek(key); } }}>{t(label)}</Button>)}
    </div>
    <div className="agenda-layout" id="meeting-agenda" ref={list}>{agenda && <MeetingAgenda
      events={visibleEvents} zone={zone} now={now} setReminder={setReminder}
      cancel={(event, trigger) => { opener.current = trigger; setCancelError(""); setPending(event); setCancelOpen(true); }} />}</div>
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
