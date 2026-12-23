import { dateLocale, t } from "./locale";
import type { CalendarStatus } from "./api";
import { ApiClient, ApiError } from "./api";
import { button, element, field } from "./editor";
import { icon } from "./icons";

const errors: Record<string, string> = {
  subscription_required: t("calendar.subscription_required"),
  invalid_calendar: t("calendar.invalid_credentials"),
  calendar_unavailable: t("calendar.unavailable"),
  calendar_not_connected: t("calendar.removed"),
};

const changes = new EventTarget();
function publish(calendar: CalendarStatus): void {
  changes.dispatchEvent(new CustomEvent("calendar", { detail: calendar }));
}

function summary(calendar: CalendarStatus): string {
  if (!calendar.connected) return calendar.configured ? t("calendar.paused") : t("calendar.disconnected");
  if (!calendar.checked_at) return t("calendar.connected");
  const time = new Date(calendar.checked_at).toLocaleString(dateLocale, { dateStyle: "short", timeStyle: "short" });
  return t("calendar.refreshed", { time });
}

function renderBusy(container: HTMLElement, calendar: CalendarStatus): void {
  container.replaceChildren();
  container.hidden = !calendar.connected || !calendar.checked_at;
  if (container.hidden) return;
  container.append(element("h3", t("calendar.busy_title")));
  if (calendar.blocked_slots) {
    container.append(element("p", t("calendar.blocked_count", { count: calendar.blocked_slots }), { class: "calendar-conflicts" }));
  }
  if (!calendar.complete) container.append(element("p", t("calendar.partial"), { class: "muted" }));
  const intervals = calendar.busy_intervals ?? [];
  if (!intervals.length) {
    container.append(element("p", t(calendar.complete ? "calendar.no_busy" : "calendar.no_conflicts"), { class: "muted" }));
    return;
  }
  const format = new Intl.DateTimeFormat(dateLocale, { dateStyle: "medium", timeStyle: "short" });
  const list = element("ul", undefined, { class: "calendar-busy-list" });
  for (const [start, end] of intervals) {
    list.append(element("li", format.formatRange(new Date(start), new Date(end))));
  }
  container.append(list);
}

async function refreshAfterError(api: ApiClient): Promise<void> {
  try { publish(await api.calendar()); } catch { /* Keep the last known connection state. */ }
}

function syncButton(): HTMLButtonElement {
  const sync = button(t("calendar.sync"), "secondary calendar-sync-button");
  sync.prepend(icon("refresh", 18));
  return sync;
}

function input(id: string, type: string, autocomplete: string): HTMLInputElement {
  return element("input", undefined, {
    id, type, autocomplete, required: "", spellcheck: "false", autocapitalize: "none",
  });
}

export async function showCalendar(content: HTMLElement, status: HTMLElement, api: ApiClient): Promise<void> {
  const section = element("section", undefined, { class: "section calendar-settings" });
  const form = element("form", undefined, { class: "calendar-form" });
  const url = input("calendar-url", "url", "off");
  url.placeholder = "https://caldav.yandex.ru/calendars/…";
  const login = input("calendar-login", "email", "off");
  const password = input("calendar-password", "password", "off");
  const submit = button(t("calendar.connect"), "primary");
  submit.type = "submit";
  const toggle = button(t("calendar.disconnect"));
  const sync = syncButton();
  const forget = button(t("calendar.forget"), "text-button error");
  const actions = element("div", undefined, { class: "calendar-actions" });
  actions.append(sync, toggle);
  const busy = element("div", undefined, { class: "calendar-busy" });
  const retry = button(t("common.retry"));
  const revoke = element("p", t("calendar.revoke_password"), { class: "muted" });
  const help = element("a", t("calendar.password_help"), {
    href: "https://yandex.ru/support/yandex-360/customers/calendar/web/ru/data-exchange/synchronization/sync-desktop",
    class: "calendar-help", target: "_blank", rel: "noopener noreferrer",
  });
  form.append(field(t("calendar.caldav"), url, t("calendar.caldav_hint")), field(t("calendar.email"), login),
    field(t("calendar.password"), password), help, submit);
  section.append(element("p", t("calendar.privacy")), form, actions, busy, forget, revoke, retry);
  content.append(section);
  let current: CalendarStatus = { connected: false };
  let running = false;

  function render(calendar: CalendarStatus): void {
    current = calendar;
    status.textContent = summary(calendar);
    const configured = calendar.connected || calendar.configured;
    form.hidden = Boolean(configured);
    actions.hidden = forget.hidden = revoke.hidden = !configured;
    sync.hidden = !calendar.connected;
    toggle.textContent = t(calendar.connected ? "calendar.disconnect" : "calendar.resume");
    retry.hidden = true;
    renderBusy(busy, calendar);
  }

  function showError(error: unknown): void {
    const reason = error instanceof ApiError ? error.reason : "";
    status.textContent = errors[reason] ?? (error instanceof ApiError && error.status === 401
      ? t("calendar.reopen") : t("calendar.network_error"));
  }

  async function run(action: () => Promise<void>): Promise<void> {
    if (running) return;
    running = true;
    submit.disabled = toggle.disabled = sync.disabled = forget.disabled = retry.disabled = true;
    try { await action(); } catch (error) { showError(error); }
    finally {
      running = false;
      submit.disabled = toggle.disabled = sync.disabled = forget.disabled = retry.disabled = false;
    }
  }

  async function synchronize(): Promise<void> {
    status.textContent = t("calendar.syncing");
    busy.hidden = true;
    try { publish(await api.syncCalendar()); }
    catch (error) {
      await refreshAfterError(api);
      throw error;
    }
  }

  changes.addEventListener("calendar", event => render((event as CustomEvent<CalendarStatus>).detail));
  async function load(): Promise<void> {
    form.hidden = actions.hidden = forget.hidden = revoke.hidden = busy.hidden = retry.hidden = true;
    status.textContent = t("common.loading_connection");
    try { publish(await api.calendar()); }
    catch (error) {
      showError(error);
      retry.hidden = error instanceof ApiError && [401, 403].includes(error.status);
    }
  }
  form.onsubmit = event => {
    event.preventDefault();
    void run(async () => {
      status.textContent = t("calendar.connecting");
      publish(await api.connectCalendar(url.value, login.value, password.value));
      form.reset();
      await synchronize();
    });
  };
  toggle.onclick = () => void run(async () => {
    const enabled = !current.connected;
    publish(await api.setCalendarEnabled(enabled));
    if (enabled) await synchronize();
  });
  sync.onclick = () => void run(synchronize);
  forget.onclick = () => void run(async () => {
    if (window.confirm(t("calendar.forget_confirm"))) publish(await api.disconnectCalendar());
  });
  retry.onclick = load;
  await load();
}

export function calendarSyncControl(
  api: ApiClient, onChange: (calendar: CalendarStatus) => void, live: () => boolean = () => false,
) {
  const row = element("div", undefined, { class: "calendar-sync" });
  const sync = syncButton();
  const status = element("p", undefined, { class: "muted", role: "status" });
  row.hidden = true;
  row.append(status, sync);
  let current: CalendarStatus = { connected: false };
  function render(calendar: CalendarStatus): void {
    current = calendar;
    row.hidden = !calendar.connected;
    status.textContent = summary(calendar);
    onChange(calendar);
  }
  changes.addEventListener("calendar", event => render((event as CustomEvent<CalendarStatus>).detail));
  async function synchronize(): Promise<void> {
    if (sync.disabled) return;
    sync.disabled = true;
    status.textContent = t("calendar.syncing");
    try { publish(await api.syncCalendar()); }
    catch (error) {
      await refreshAfterError(api);
      status.textContent = error instanceof ApiError && error.reason === "calendar_not_connected"
        ? t("calendar.removed") : t("calendar.sync_error");
    } finally { sync.disabled = false; }
  }
  void api.calendar().then(calendar => {
    render(calendar);
    if (calendar.connected && (live() || !calendar.checked_at)) void synchronize();
  }, () => undefined);
  sync.onclick = synchronize;
  const refresh = () => {
    if (row.isConnected && document.visibilityState === "visible" && current.connected && live()) {
      void synchronize();
    }
  };
  document.addEventListener("visibilitychange", refresh);
  setInterval(refresh, 60_000);
  return { node: row, refresh: synchronize };
}
