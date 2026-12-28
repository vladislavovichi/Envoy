import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { InvalidApiResponse } from "./api-validation";
import { t } from "./locale";
import { ApiError, type ApiClient, type Meeting } from "./api";
import { day, filterMeetings, meetingTimes, type Week } from "./meeting-dates";
import { MeetingAgenda } from "./meeting-agenda";
import { Button, Icon, Modal } from "./ui";

export { filterMeetings, meetingTimes } from "./meeting-dates";

export function MeetingQuickAdd({ edit, hidden }: { edit: () => void; hidden: boolean }) {
  return <Button className="primary glass-button agenda-quick-add" hidden={hidden}
    aria-label={t("meetings.set_meeting_terms")} onClick={edit}><Icon name="plus" size={28} /></Button>;
}

export function Meetings({ api, edit, active }: { api: ApiClient; edit: () => void; active: boolean }) {
  const [agenda, setAgenda] = useState<{ events: Meeting[]; zone: string }>();
  const [week, setWeek] = useState<Week>("all");
  const [message, setMessage] = useState("");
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
  const events = agenda?.events ?? [];
  const zone = agenda?.zone ?? "UTC";
  const now = new Date();
  const status = message || (agenda ? t("meetings.count", { count: events.length, timezone: zone }) : "");

  useLayoutEffect(() => {
    if (cancelOpen && cancelError && !cancelling) confirm.current?.focus({ preventScroll: true });
  }, [cancelOpen, cancelError, cancelling]);

  async function load() {
    if (writes || cancelOpen) return;
    const current = ++revision.current;
    setLoading(true);
    setMessage(t("meetings.loading"));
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
    const remaining = events.filter(meeting => meeting.id !== event.id);
    opener.current = null;
    setCancelOpen(false);
    setAgenda(current => current && { ...current, events: current.events.filter(meeting => meeting.id !== event.id) });
    setMessage(t("meetings.remaining", { message: result, count: remaining.length }));
  }

  return <section className="content meetings-panel" hidden={!active}>
    <div className="agenda-title">
      <h1>{t("meetings.title")}</h1>
      <div className="agenda-actions">
        <Button ref={refresh} aria-label={t("meetings.refresh")} disabled={loading || writes > 0} onClick={() => void load()}>
          <Icon name="refresh" size={19} />
        </Button>
        <Button className="primary glass-button agenda-add" aria-label={t("meetings.set_meeting_terms")} onClick={edit}>
          {t("meetings.set_terms")}
        </Button>
      </div>
      <p className="muted" role="status">{status}</p>
    </div>
    <div className="week-filter" role="group" aria-label={t("meetings.period")} hidden={!agenda}>
      {([["all", "meetings.all"], ["this", "meetings.this_week"], ["next", "meetings.next_week"]] as const).map(([key, label]) =>
        <Button key={key} className="text-button" aria-pressed={week === key} onClick={() => setWeek(key)}>{t(label)}</Button>)}
    </div>
    <div className="agenda-layout">{agenda && <MeetingAgenda
      events={filterMeetings(events, zone, week, now)} zone={zone} now={now} setReminder={setReminder}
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
