import { ApiError, type ApiClient, type Meeting } from "./api";
import { calendarDay, dayChoices, weekStart } from "./schedule";
import { icon } from "./icons";
import { button, element } from "./dom";
import { webApp } from "./telegram";

function day(value: string, timeZone: string): string {
  return new Date(value).toLocaleDateString("ru-RU", {
    timeZone, day: "numeric", month: "short", year: "numeric",
  });
}

function time(value: string, timeZone: string): string {
  return new Date(value).toLocaleTimeString("ru-RU", { timeZone, hour: "2-digit", minute: "2-digit" });
}

export function meetingTimes(start: string, end: string | null, zone: string): string {
  if (!end) return time(start, zone);
  const date = day(start, zone) === day(end, zone) ? "" : day(end, zone) + " ";
  return `${time(start, zone)} – ${date}${time(end, zone)}`;
}

type Week = "this" | "next" | "all";

export function filterMeetings(events: Meeting[], zone: string, week: Week, now = new Date()): Meeting[] {
  if (week === "all") return events;
  const monday = weekStart(dayChoices(zone, now)[0]);
  const start = week === "next" ? calendarDay(monday, 7) : monday;
  const end = calendarDay(start, 7);
  return events.filter(event => {
    const date = dayChoices(zone, new Date(event.start))[0];
    return date >= start && date < end;
  });
}

function dateLabel(start: string, zone: string, now: Date): [string, string] {
  const date = new Date(start);
  const [today, tomorrow] = dayChoices(zone, now);
  const [key] = dayChoices(zone, date);
  const label = key === today ? "Сегодня" : key === tomorrow ? "Завтра"
    : date.toLocaleDateString("ru-RU", { timeZone: zone, weekday: "long" });
  return [label.charAt(0).toUpperCase() + label.slice(1),
    date.toLocaleDateString("ru-RU", { timeZone: zone, day: "numeric", month: "long" })];
}

function card(
  event: Meeting, zone: string, now: Date, featured: boolean,
  cancel: () => void, setReminder: (enabled: boolean) => Promise<string | null>,
): HTMLElement {
  const item = element("article", undefined, { class: featured ? "hero" : "meeting-card" });
  const details = element("details");
  const row = element("summary");
  const title = element("strong", event.title || event.place || "Встреча");
  const start = element("time", time(event.start, zone), { datetime: event.start });
  const info = element("small", undefined, { class: "meeting-meta" });
  if (event.username) {
    const url = `https://t.me/${encodeURIComponent(event.username)}`;
    const link = element("a", `@${event.username}`, { href: url });
    link.onclick = click => {
      const app = webApp();
      if (app?.openTelegramLink) {
        click.preventDefault();
        app.openTelegramLink(url);
      }
    };
    info.append(link);
  }
  const chat = element("span", `ID чата ${event.chat_id}`);
  info.append(chat);
  const indicators = element("span", undefined, { class: "meeting-indicators" });
  indicators.append(icon("chevron", 16));
  if (featured) {
    const date = element("span", dateLabel(event.start, zone, now).join(" · "), { class: "hero-date" });
    date.prepend(icon("calendar", 17));
    if (event.end) chat.append(` · ${Math.round((Date.parse(event.end) - Date.parse(event.start)) / 60000)} мин`);
    row.append(date, start, title, info, indicators);
  } else {
    if (event.end) start.append(element("small", time(event.end, zone)));
    const timing = element("span", undefined, { class: "meeting-timing" });
    const text = element("span");
    timing.append(start, indicators);
    text.append(title, info);
    row.append(timing, text);
  }
  details.append(row, element("p", meetingTimes(event.start, event.end, zone)));
  if (event.title && event.place) details.append(element("p", event.place));
  const reminder = element("p");
  details.append(reminder);

  const bell = button("", "meeting-control meeting-bell");
  bell.append(icon("bell", 20));
  bell.setAttribute("aria-label", "Напоминание о встрече");
  const cancelButton = button("", "meeting-control meeting-cancel");
  cancelButton.append(icon("calendarCancel", 19));
  cancelButton.setAttribute("aria-label", "Отменить встречу");
  cancelButton.title = "Отменить встречу";
  cancelButton.onclick = cancel;
  const feedback = element("p", undefined, { class: "feedback meeting-feedback", role: "status" });
  const controls = element("div", undefined, { class: "meeting-controls" });
  controls.append(bell, cancelButton);
  item.append(details, controls, feedback);

  function showReminder(): void {
    bell.disabled = !event.reminder_available;
    bell.setAttribute("aria-pressed", String(Boolean(event.reminder)));
    reminder.textContent = event.reminder
      ? `Напоминание в боте · ${day(event.reminder, zone)} ${time(event.reminder, zone)}`
      : event.reminder_available ? "Напоминание выключено" : "Нет запланированного напоминания";
    bell.title = reminder.textContent;
  }

  bell.onclick = async () => {
    bell.disabled = cancelButton.disabled = true;
    feedback.textContent = "";
    feedback.classList.remove("error");
    try {
      event.reminder = await setReminder(!event.reminder);
      feedback.textContent = event.reminder ? "Напоминание включено" : "Напоминание выключено";
    } catch (error) {
      feedback.classList.add("error");
      if (error instanceof ApiError && error.status === 404) {
        event.reminder_available = false;
        event.reminder = null;
        feedback.textContent = "Напоминание больше недоступно.";
      } else {
        feedback.textContent = "Не удалось изменить напоминание. Попробуйте ещё раз.";
      }
    } finally {
      showReminder();
      cancelButton.disabled = false;
    }
  };
  showReminder();
  return item;
}

export function meetingsPanel(api: ApiClient, edit: () => void) {
  const panel = element("section", undefined, { class: "content meetings-panel" });
  const refresh = button("", "secondary");
  refresh.setAttribute("aria-label", "Обновить встречи");
  refresh.append(icon("refresh", 19));
  const header = element("div", undefined, { class: "agenda-title" });
  const heading = element("div");
  const actions = element("div", undefined, { class: "agenda-actions" });
  const add = button("", "primary");
  add.append(icon("plus"));
  add.setAttribute("aria-label", "Задать условия встречи");
  add.onclick = edit;
  const status = element("p", undefined, { class: "muted", role: "status" });
  heading.append(element("h1", "Мои встречи"), status);
  actions.append(refresh, add);
  header.append(heading, actions);
  const body = element("div");
  const dialog = element("dialog", undefined, { class: "confirmation meeting-confirmation", "aria-labelledby": "meeting-cancel-title" });
  const dialogContent = element("div", undefined, { class: "dialog-content" });
  const details = element("p");
  const dialogError = element("p", undefined, { class: "feedback error", role: "alert" });
  const dialogActions = element("div", undefined, { class: "actions dialog-actions" });
  const keep = button("Оставить встречу");
  const confirm = button("Отменить встречу", "secondary error");
  dialogActions.append(keep, confirm);
  dialogContent.append(
    element("h2", "Отменить встречу?", { id: "meeting-cancel-title" }),
    details,
    element("p", "Встреча будет отменена для обоих участников. Envoy попробует известить собеседника."),
    dialogError,
    dialogActions,
  );
  dialog.append(dialogContent);
  panel.append(header, body, dialog);
  let revision = 0;
  let writes = 0;
  let week: Week = "all";
  let events: Meeting[] = [];
  let zone = "UTC";

  function showCount(): void {
    status.textContent = `Всего встреч · ${events.length} · ${zone}`;
  }

  async function mutate<T>(action: () => Promise<T>): Promise<T> {
    revision++;
    writes++;
    refresh.disabled = true;
    try {
      return await action();
    } finally {
      showCount();
      refresh.disabled = --writes > 0;
    }
  }

  keep.onclick = () => dialog.close();
  dialog.oncancel = event => {
    if (confirm.disabled) event.preventDefault();
  };

  function confirmCancellation(event: Meeting): void {
    const name = event.title || event.place || "Встреча";
    details.replaceChildren(
      element("strong", name),
      element("br"),
      `${day(event.start, zone)} · ${meetingTimes(event.start, event.end, zone)}`,
    );
    dialogError.textContent = "";
    confirm.onclick = async () => {
      keep.disabled = confirm.disabled = true;
      dialogError.textContent = "";
      let message = "Встреча отменена";
      try {
        await mutate(() => api.cancelMeeting(event.id));
      } catch (error) {
        if (!(error instanceof ApiError && error.status === 404)) {
          dialogError.textContent = "Не удалось отменить встречу. Попробуйте ещё раз.";
          return;
        }
        message = "Встреча больше недоступна";
      } finally {
        keep.disabled = confirm.disabled = false;
      }
      dialog.close();
      events = events.filter(meeting => meeting.id !== event.id);
      render();
      status.textContent = `${message} · Осталось встреч ${events.length}`;
      refresh.focus({ preventScroll: true });
    };
    dialog.showModal();
    keep.focus();
  }

  function render(): void {
    const now = new Date();
    const [first, ...rest] = filterMeetings(events, zone, week, now);
    const meetingCard = (event: Meeting, featured: boolean) => card(
      event, zone, now, featured,
      () => confirmCancellation(event),
      async enabled => (await mutate(() => api.setMeetingReminder(event.id, enabled))).reminder,
    );
    body.replaceChildren();
    if (first) body.append(meetingCard(first, true));
    const filters = element("div", undefined, { class: "week-filter", role: "group", "aria-label": "Период" });
    for (const [key, label] of [["this", "Эта неделя"], ["next", "Следующая"], ["all", "Все"]] as const) {
      const tab = button(label, "text-button");
      tab.setAttribute("aria-pressed", String(key === week));
      tab.onclick = () => {
        week = key;
        render();
        body.querySelector<HTMLButtonElement>('.week-filter [aria-pressed="true"]')?.focus({ preventScroll: true });
      };
      filters.append(tab);
    }
    body.append(filters);
    if (!first) {
      body.append(element("p", "В этот период встреч пока нет.", { class: "notice" }));
      const create = button("Задать условия встречи", "text-button");
      create.onclick = edit;
      body.append(create);
    }
    let previous = "";
    let group = element("div");
    for (const event of rest) {
      const key = dayChoices(zone, new Date(event.start))[0];
      if (previous !== key) {
        const [label, date] = dateLabel(event.start, zone, now);
        const heading = element("h2", label);
        heading.append(element("small", date));
        group = element("div", undefined, { class: "agenda-group" });
        body.append(heading, group);
        previous = key;
      }
      group.append(meetingCard(event, false));
    }
  }

  async function load(): Promise<void> {
    if (writes || dialog.open) return;
    const current = ++revision;
    refresh.disabled = true;
    status.textContent = "Загружаем встречи…";
    try {
      const { meetings, timezone } = await api.meetings();
      if (current !== revision) return;
      events = meetings;
      zone = timezone;
      showCount();
      render();
    } catch (error) {
      if (current !== revision) return;
      const statusCode = error instanceof ApiError ? error.status : null;
      if (statusCode === 401 || statusCode === 403) body.replaceChildren();
      if (statusCode === 401) {
        status.textContent = "Откройте Mini App заново из Telegram.";
      } else if (statusCode === 403) {
        status.textContent = "Для просмотра встреч нужен доступ к Envoy.";
      } else {
        status.textContent = body.hasChildNodes()
          ? "Не удалось обновить встречи. Показаны данные последней загрузки."
          : "Не удалось загрузить встречи. Нажмите ↻ для повтора.";
      }
    } finally {
      if (current === revision) refresh.disabled = false;
    }
  }

  refresh.onclick = () => void load();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !panel.hidden) void load();
  });
  return { panel, load };
}
