import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { dateLocale, t } from "./locale";
import { ApiError, type ApiClient, type CalendarStatus } from "./api";
import { validCalendarSchedule, type CalendarSchedule } from "./mandate";
import { calendarFreePeriods } from "./schedule";
import { Button, Field, Icon, Modal } from "./ui";

const errors: Record<string, string> = {
  subscription_required: t("calendar.subscription_required"),
  invalid_calendar: t("calendar.invalid_credentials"),
  calendar_unavailable: t("calendar.unavailable"),
  calendar_not_connected: t("calendar.removed"),
};

function calendarError(error: unknown): string {
  const reason = error instanceof ApiError ? error.reason : "";
  return errors[reason] ?? (error instanceof ApiError && error.status === 401
    ? t("calendar.reopen") : t("calendar.network_error"));
}

const changes = new EventTarget();
function publish(calendar: CalendarStatus): void {
  changes.dispatchEvent(new CustomEvent("calendar", { detail: calendar }));
}
function useCalendar(onPublish: () => void) {
  const [calendar, setCalendar] = useState<CalendarStatus>();
  const callback = useRef(onPublish);
  callback.current = onPublish;
  useEffect(() => {
    const receive = (event: Event) => {
      setCalendar((event as CustomEvent<CalendarStatus>).detail);
      callback.current();
    };
    changes.addEventListener("calendar", receive);
    return () => changes.removeEventListener("calendar", receive);
  }, []);
  return [calendar, setCalendar] as const;
}

function summary(calendar: CalendarStatus): string {
  if (!calendar.connected) return calendar.configured ? t("calendar.paused") : t("calendar.disconnected");
  if (!calendar.checked_at) return t("calendar.connected");
  const time = new Date(calendar.checked_at).toLocaleString(dateLocale, { dateStyle: "short", timeStyle: "short" });
  return t("calendar.refreshed", { time });
}

function BusyIntervals({ calendar, syncing }: { calendar: CalendarStatus; syncing: boolean }) {
  const intervals = calendar.busy_intervals ?? [];
  const format = new Intl.DateTimeFormat(dateLocale, { dateStyle: "medium", timeStyle: "short" });
  return <div className="calendar-busy" aria-busy={syncing}>
    <h3>{t("calendar.busy_title")}</h3>
    {!!calendar.blocked_slots && <p className="calendar-conflicts">{t("calendar.blocked_count", { count: calendar.blocked_slots })}</p>}
    {!calendar.complete && <p className="muted">{t("calendar.partial")}</p>}
    {intervals.length ? <ul className="calendar-busy-list">{intervals.map(([start, end], index) =>
      <li key={index}>{format.formatRange(new Date(start), new Date(end))}</li>)}</ul>
      : <p className="muted">{t(calendar.complete ? "calendar.no_busy" : "calendar.no_conflicts")}</p>}
  </div>;
}

async function synchronize(api: ApiClient): Promise<void> {
  try { publish(await api.syncCalendar()); }
  catch (error) {
    try { publish(await api.calendar()); } catch { /* Keep the last known connection state. */ }
    throw error;
  }
}

function SyncButton({ onClick, disabled, syncing, hidden }: {
  onClick: () => void; disabled: boolean; syncing: boolean; hidden?: boolean;
}) {
  return <Button className="secondary calendar-sync-button" data-syncing={syncing} {...{ onClick, disabled, hidden }}>
    <Icon name="refresh" size={18} />{t("calendar.sync")}
  </Button>;
}

export function CalendarSettings({ api }: { api: ApiClient }) {
  const [message, setMessage] = useState(t("common.loading_connection"));
  const [running, setRunning] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [retry, setRetry] = useState(false);
  const [forgetOpen, setForgetOpen] = useState(false);
  const [forgetError, setForgetError] = useState("");
  const forgetTrigger = useRef<HTMLButtonElement>(null);
  const calendarUrl = useRef<HTMLInputElement>(null);
  const forgetTitle = useId();
  const forgetDescription = useId();
  const [calendar] = useCalendar(() => { setMessage(""); setRetry(false); });
  const configured = Boolean(calendar?.connected || calendar?.configured);

  async function load() {
    setRetry(false);
    setMessage(t("common.loading_connection"));
    try { publish(await api.calendar()); }
    catch (error) {
      setMessage(calendarError(error));
      setRetry(!(error instanceof ApiError && [401, 403].includes(error.status)));
    }
  }
  useEffect(() => { void load(); }, [api]);

  async function run(action: () => Promise<void>) {
    if (running) return;
    setRunning(true);
    try { await action(); } catch (error) { setMessage(calendarError(error)); }
    finally { setRunning(false); }
  }
  async function sync() {
    setSyncing(true);
    setMessage(t("calendar.syncing"));
    try {
      await synchronize(api);
      setMessage("");
    } finally { setSyncing(false); }
  }
  function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    void run(async () => {
      setMessage(t("calendar.connecting"));
      publish(await api.connectCalendar(String(values.get("url")), String(values.get("login")), String(values.get("password"))));
      form.reset();
      await sync();
    });
  }

  const input = { autoComplete: "off", autoCapitalize: "none", spellCheck: false, required: true };
  return <section className="calendar-settings">
    <div className="calendar-connection">
      <Icon name="calendar" size={23} />
      <div>
        <p role="status">{message || (calendar && summary(calendar))}</p>
        <p>{t("calendar.privacy")}</p>
      </div>
    </div>
    <form className="calendar-form" hidden={!calendar || configured} onSubmit={connect}>
      <Field id="calendar-url" label={t("calendar.caldav")} hint={t("calendar.caldav_hint")}>
        <input {...input} ref={calendarUrl} id="calendar-url" name="url" type="url" aria-describedby="calendar-url-hint"
          placeholder="https://caldav.yandex.ru/calendars/…" />
      </Field>
      <Field id="calendar-login" label={t("calendar.email")}>
        <input {...input} id="calendar-login" name="login" type="email" />
      </Field>
      <Field id="calendar-password" label={t("calendar.password")}>
        <input {...input} id="calendar-password" name="password" type="password" />
      </Field>
      <a className="calendar-help" target="_blank" rel="noopener noreferrer"
        href="https://yandex.ru/support/yandex-360/customers/calendar/web/ru/data-exchange/synchronization/sync-desktop">{t("calendar.password_help")}</a>
      <Button className="primary" type="submit" disabled={running}>{t("calendar.connect")}</Button>
    </form>
    <div className="calendar-actions" hidden={!configured}>
      <SyncButton disabled={running} syncing={syncing} hidden={!calendar?.connected} onClick={() => void run(sync)} />
      <Button disabled={running} onClick={() => void run(async () => {
        const enabled = !calendar?.connected;
        publish(await api.setCalendarEnabled(enabled));
        if (enabled) await sync();
      })}>{t(calendar?.connected ? "calendar.disconnect" : "calendar.resume")}</Button>
    </div>
    {calendar?.connected && calendar.checked_at && <BusyIntervals calendar={calendar} syncing={syncing} />}
    <Button ref={forgetTrigger} className="text-button error" aria-haspopup="dialog" hidden={!configured} disabled={running}
      onClick={() => { setForgetError(""); setForgetOpen(true); }}>{t("calendar.forget")}</Button>
    <Modal open={forgetOpen} busy={running} focus="[data-keep-calendar]" className="confirmation calendar-confirmation"
      aria-labelledby={forgetTitle} aria-describedby={forgetDescription} onClose={() => {
        setForgetOpen(false);
        if (configured) forgetTrigger.current?.focus({ preventScroll: true });
        else calendarUrl.current?.focus();
      }}>
      <div className="dialog-content">
        <h2 id={forgetTitle}>{t("calendar.forget_confirm")}</h2>
        <p id={forgetDescription}>{t("calendar.forget_description")}</p>
        <p className={forgetError ? "feedback error" : "feedback"} role="status">
          {running && forgetOpen ? t("calendar.forgetting") : forgetError}
        </p>
        <div className="actions dialog-actions">
          <Button data-keep-calendar disabled={running} onClick={() => setForgetOpen(false)}>{t("common.cancel")}</Button>
          <Button className="secondary error" aria-disabled={running} onClick={() => void run(async () => {
            setForgetError("");
            try {
              publish(await api.disconnectCalendar());
              setForgetOpen(false);
            } catch (error) { setForgetError(calendarError(error)); }
          })}>{t(forgetError ? "common.retry" : "calendar.forget")}</Button>
        </div>
      </div>
    </Modal>
    <p className="muted" hidden={!configured}>{t("calendar.revoke_password")}</p>
    <Button hidden={!retry} disabled={running} onClick={() => void load()}>{t("common.retry")}</Button>
  </section>;
}

export function CalendarFreePeriods({ calendar, schedule, zone }: {
  calendar: CalendarStatus; schedule: CalendarSchedule; zone: string;
}) {
  let periods: [number, number][] | undefined;
  if (calendar.connected && calendar.complete && calendar.checked_from && calendar.checked_until
    && validCalendarSchedule(schedule)) {
    try {
      const lower = Date.parse(calendar.checked_from);
      const upper = Date.parse(calendar.checked_until);
      periods = calendarFreePeriods(schedule, zone, [
        ...(calendar.busy_intervals ?? []), ...(calendar.reserved_intervals ?? []),
      ]).map(([start, end]): [number, number] => [Math.max(start, lower), Math.min(end, upper)])
        .filter(([start, end]) => end > start);
    } catch { /* The editor may contain an unfinished timezone. */ }
  }
  const format = periods?.length
    ? new Intl.DateTimeFormat(dateLocale, { timeZone: zone, weekday: "short", day: "numeric", month: "short",
      hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
    : undefined;
  return <div className="calendar-free">
    <strong>{t("calendar.free_next_week")}</strong>
    {format && periods ? <ul>{periods.map(([start, end]) =>
      <li key={start}>{format.formatRange(start, end)}</li>)}</ul>
      : <p className="muted">{t(periods ? "calendar.no_free" : calendar.connected ? "calendar.exact_required" : "calendar.connect_for_availability")}</p>}
  </div>;
}

export function CalendarSync({ api, onChange, autoRefresh }: {
  api: ApiClient; onChange: (calendar: CalendarStatus) => void; autoRefresh: boolean;
}) {
  const [message, setMessage] = useState("");
  const [running, setRunning] = useState(false);
  const [calendar, setCalendar] = useCalendar(() => setMessage(""));
  const callback = useRef(onChange);
  callback.current = onChange;
  useEffect(() => {
    let current = true;
    void api.calendar().then(value => { if (current) setCalendar(previous => previous ?? value); }, () => undefined);
    return () => { current = false; };
  }, [api, setCalendar]);
  useEffect(() => {
    if (!calendar) return;
    callback.current(calendar);
  }, [calendar]);
  const pending = useRef(false);
  async function sync() {
    if (pending.current) return;
    pending.current = true;
    setRunning(true);
    setMessage(t("calendar.syncing"));
    try { await synchronize(api); }
    catch (error) {
      setMessage(error instanceof ApiError && error.reason === "calendar_not_connected"
        ? t("calendar.removed") : t("calendar.sync_error"));
    } finally { pending.current = false; setRunning(false); }
  }
  useEffect(() => {
    if (!autoRefresh || !calendar?.connected) return;
    function refreshVisible() {
      if (document.visibilityState === "visible") void sync();
    }
    refreshVisible();
    const timer = window.setInterval(refreshVisible, 60_000);
    document.addEventListener("visibilitychange", refreshVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshVisible);
    };
  }, [api, autoRefresh, calendar?.connected]);
  return <div className="calendar-sync" hidden={!calendar?.connected}>
    <p className="muted" role="status">{message || (calendar && summary(calendar))}</p>
    <SyncButton disabled={running} syncing={running} onClick={() => void sync()} />
  </div>;
}
