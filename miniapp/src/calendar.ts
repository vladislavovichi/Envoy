import { dateLocale, t } from "./locale";
import type { CalendarStatus } from "./api";
import { ApiClient, ApiError } from "./api";
import { button, element, field } from "./editor";

const errors: Record<string, string> = {
  subscription_required: t("calendar.subscription_required"),
  invalid_calendar: t("calendar.invalid_credentials"),
  calendar_unavailable: t("calendar.unavailable"),
};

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
  const disconnect = button(t("calendar.disconnect"));
  const retry = button(t("common.retry"));
  const revoke = element("p", t("calendar.revoke_password"), { class: "muted" });
  const help = element("a", t("calendar.password_help"), {
    href: "https://yandex.ru/support/yandex-360/customers/calendar/web/ru/data-exchange/synchronization/sync-desktop",
    class: "calendar-help",
    target: "_blank",
    rel: "noopener noreferrer",
  });
  form.append(
    field(t("calendar.caldav"), url, t("calendar.caldav_hint")),
    field(t("calendar.email"), login),
    field(t("calendar.password"), password),
    help,
    submit,
  );
  section.append(
    element("p", t("calendar.privacy")),
    form, disconnect, revoke, retry,
  );
  content.append(section);

  function render(connected: boolean): void {
    status.textContent = connected ? t("calendar.connected") : t("calendar.disconnected");
    form.hidden = connected;
    disconnect.hidden = !connected;
    revoke.hidden = !connected;
    retry.hidden = true;
  }

  function showError(error: unknown): void {
    const reason = error instanceof ApiError ? error.reason : "";
    status.textContent = errors[reason] ?? (
      error instanceof ApiError && error.status === 401
        ? t("calendar.reopen")
        : t("calendar.network_error")
    );
  }

  async function load(): Promise<void> {
    form.hidden = disconnect.hidden = revoke.hidden = retry.hidden = true;
    status.textContent = t("common.loading_connection");
    try {
      render((await api.calendar()).connected);
    } catch (error) {
      showError(error);
      retry.hidden = error instanceof ApiError && [401, 403].includes(error.status);
    }
  }

  form.onsubmit = async (event) => {
    event.preventDefault();
    submit.disabled = true;
    status.textContent = t("calendar.connecting");
    try {
      render((await api.connectCalendar(url.value, login.value, password.value)).connected);
      form.reset();
    } catch (error) {
      showError(error);
    } finally {
      submit.disabled = false;
    }
  };
  disconnect.onclick = async () => {
    disconnect.disabled = true;
    try {
      render((await api.disconnectCalendar()).connected);
    } catch (error) {
      showError(error);
    } finally {
      disconnect.disabled = false;
    }
  };
  retry.onclick = load;
  await load();
}

export function calendarSyncControl(api: ApiClient): HTMLElement {
  const row = element("div", undefined, { class: "calendar-sync" });
  const sync = button(t("calendar.sync"), "text-button");
  const status = element("p", undefined, { class: "muted", role: "status" });
  row.hidden = true;
  row.append(status, sync);

  function render(calendar: CalendarStatus): void {
    row.hidden = !calendar.connected;
    const time = calendar.checked_at
      ? new Date(calendar.checked_at).toLocaleString(dateLocale, { dateStyle: "short", timeStyle: "short" })
      : null;
    status.textContent = time ? t("calendar.refreshed", { time }) : t("calendar.synced");
  }

  void api.calendar().then(render, () => undefined);
  sync.onclick = async () => {
    sync.disabled = true;
    status.textContent = t("calendar.syncing");
    try {
      render(await api.syncCalendar());
    } catch (error) {
      status.textContent = error instanceof ApiError && error.reason === "calendar_not_connected"
        ? t("calendar.removed")
        : t("calendar.sync_error");
    } finally {
      sync.disabled = false;
    }
  };
  return row;
}
