import type { CalendarStatus } from "./api";
import { ApiClient, ApiError } from "./api";
import { button, element, field } from "./editor";

const errors: Record<string, string> = {
  subscription_required: "Чтобы подключить календарь, оформите подписку в разделе «Профиль».",
  invalid_calendar: "Проверьте ссылку CalDAV, почту Яндекс ID и пароль приложения.",
  calendar_unavailable: "Не удалось проверить календарь. Проверьте ссылку CalDAV и доступ к календарю в Яндексе.",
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
  const submit = button("Подключить", "primary");
  submit.type = "submit";
  const disconnect = button("Отключить");
  const retry = button("Повторить");
  const revoke = element("p", "Отозвать пароль можно в настройках Яндекс ID.", { class: "muted" });
  const help = element("a", "Как создать пароль приложения", {
    href: "https://yandex.ru/support/yandex-360/customers/calendar/web/ru/data-exchange/synchronization/sync-desktop",
    class: "calendar-help",
    target: "_blank",
    rel: "noopener noreferrer",
  });
  form.append(
    field("Ссылка CalDAV", url, "Откройте настройки нужного календаря → Экспорт → CalDAV."),
    field("Почта Яндекс ID", login),
    field("Пароль приложения «Календарь»", password),
    help,
    submit,
  );
  section.append(
    element("p", "Envoy проверяет занятость. Названия и описания событий остаются в календаре."),
    form, disconnect, revoke, retry,
  );
  content.append(section);

  function render(connected: boolean): void {
    status.textContent = connected ? "Календарь подключён" : "Календарь не подключён";
    form.hidden = connected;
    disconnect.hidden = !connected;
    revoke.hidden = !connected;
    retry.hidden = true;
  }

  function showError(error: unknown): void {
    const reason = error instanceof ApiError ? error.reason : "";
    status.textContent = errors[reason] ?? (
      error instanceof ApiError && error.status === 401
        ? "Откройте настройки календаря заново из чата с Envoy."
        : "Не удалось связаться с Envoy. Попробуйте ещё раз."
    );
  }

  async function load(): Promise<void> {
    form.hidden = disconnect.hidden = revoke.hidden = retry.hidden = true;
    status.textContent = "Проверяем подключение…";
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
    status.textContent = "Подключаем календарь…";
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
  const sync = button("Синхронизировать", "text-button");
  const status = element("p", undefined, { class: "muted", role: "status" });
  row.hidden = true;
  row.append(status, sync);

  function render(calendar: CalendarStatus): void {
    row.hidden = !calendar.connected;
    const time = calendar.checked_at
      ? new Date(calendar.checked_at).toLocaleString("ru", { dateStyle: "short", timeStyle: "short" })
      : null;
    status.textContent = time ? `Яндекс Календарь · обновлён ${time}` : "Яндекс Календарь подключён";
  }

  void api.calendar().then(render, () => undefined);
  sync.onclick = async () => {
    sync.disabled = true;
    status.textContent = "Синхронизируем Яндекс Календарь…";
    try {
      render(await api.syncCalendar());
    } catch (error) {
      status.textContent = error instanceof ApiError && error.reason === "calendar_not_connected"
        ? "Яндекс Календарь отключён."
        : "Не удалось обновить Яндекс Календарь. Попробуйте ещё раз.";
    } finally {
      sync.disabled = false;
    }
  };
  return row;
}
