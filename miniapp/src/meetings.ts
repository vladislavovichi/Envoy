import { InvalidApiResponse } from "./api-validation";
import { dateLocale, t } from "./locale";
import { ApiError, type ApiClient, type Meeting } from "./api";
import { calendarDay, dayChoices, weekStart } from "./schedule";
import { icon } from "./icons";
import { button, element, playGlint } from "./dom";
import { webApp } from "./telegram";

function day(value: string, timeZone: string): string {
  return new Date(value).toLocaleDateString(dateLocale, {
    timeZone, day: "numeric", month: "short", year: "numeric",
  });
}

function time(value: string, timeZone: string): string {
  return new Date(value).toLocaleTimeString(dateLocale, { timeZone, hour: "2-digit", minute: "2-digit" });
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
  const label = key === today ? t("meetings.today") : key === tomorrow ? t("meetings.tomorrow")
    : date.toLocaleDateString(dateLocale, { timeZone: zone, weekday: "long" });
  return [label.charAt(0).toUpperCase() + label.slice(1),
    date.toLocaleDateString(dateLocale, { timeZone: zone, day: "numeric", month: "long" })];
}

function card(
  event: Meeting, zone: string, now: Date, featured: boolean,
  cancel: (opener: HTMLButtonElement) => void, setReminder: (enabled: boolean) => Promise<string | null>,
): HTMLElement {
  const item = element("article", undefined, { class: featured ? "hero" : "meeting-card" });
  const title = event.title || event.place || t("meetings.default_title");
  const start = element("time", time(event.start, zone), { datetime: event.start });
  const duration = event.end ? t("meetings.duration", { minutes: Math.round((Date.parse(event.end) - Date.parse(event.start)) / 60000) }) : "";
  const meta = element("p", undefined, { class: "meeting-meta" });
  if (!featured) meta.append(start);
  if (duration) meta.append(element("span", duration));
  const copy = element("div", undefined, { class: "meeting-copy" });
  if (featured) {
    copy.append(element("p", dateLabel(event.start, zone, now).join(", "), { class: "hero-date" }), start);
  }
  copy.append(element(featured ? "h2" : "h3", title), meta);

  const contact: Node[] = [];
  if (event.first_name) contact.push(element("span", event.first_name));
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
    contact.push(link);
  }
  const reminder = element("span");
  const bell = button("", "meeting-control meeting-bell");
  bell.append(icon("bell", 20));
  bell.setAttribute("aria-label", t("meetings.reminder"));
  const cancelButton = button(t("meetings.cancel"), "secondary error meeting-cancel");
  cancelButton.prepend(icon("calendarCancel", 19));
  cancelButton.setAttribute("aria-haspopup", "dialog");
  cancelButton.onclick = () => cancel(cancelButton);

  const detailId = `meeting-details-${event.id}`;
  const detail = element("div", undefined, { id: detailId, class: "meeting-details", inert: "" });
  const clip = element("div", undefined, { class: "meeting-details-clip" });
  const details = element("div", undefined, { class: "meeting-details-content" });
  const facts = element("dl", undefined, { class: "meeting-facts" });

  function fact(label: string, symbol: Parameters<typeof icon>[0], ...value: (Node | string)[]): HTMLElement {
    const row = element("div", undefined, { class: "meeting-fact" });
    const badge = element("span", undefined, { class: "meeting-fact-icon", "aria-hidden": "true" });
    badge.append(icon(symbol, 17));
    const term = element("dt", label);
    term.prepend(badge);
    const description = element("dd");
    description.append(...value);
    row.append(term, description);
    return row;
  }

  facts.append(fact(t("meetings.time"), "clock", meetingTimes(event.start, event.end, zone)));
  if (event.title && event.place) facts.append(fact(t("meetings.place"), "pin", event.place));
  if (contact.length) facts.append(fact(t("meetings.participant"), "person", ...contact));
  const options = element("div", undefined, { class: "meeting-options" });
  const notifications = element("dl", undefined, { class: "meeting-facts" });
  notifications.append(fact(t("meetings.bot_reminder"), "bell", reminder));
  options.append(notifications, cancelButton);
  details.append(facts, options);
  clip.append(details);
  detail.append(clip);

  const expand = button("", "meeting-control meeting-expand");
  expand.append(icon("chevron", 20));
  expand.setAttribute("aria-label", t("meetings.details", { title }));
  expand.setAttribute("aria-controls", detailId);
  expand.setAttribute("aria-expanded", "false");
  expand.onclick = () => {
    const open = detail.inert;
    expand.setAttribute("aria-expanded", String(open));
    detail.inert = !open;
    if (open) playGlint(item);
  };
  const controls = element("div", undefined, { class: "meeting-controls" });
  controls.append(bell, expand);
  const row = element("div", undefined, { class: "meeting-row" });
  row.append(copy, controls);
  const feedback = element("p", undefined, { class: "feedback meeting-feedback", role: "status" });
  item.append(row, detail, feedback);

  function showReminder(): void {
    bell.disabled = !event.reminder_available;
    bell.setAttribute("aria-pressed", String(Boolean(event.reminder)));
    reminder.textContent = event.reminder
      ? `${day(event.reminder, zone)} · ${time(event.reminder, zone)}`
      : event.reminder_available ? t("meetings.disabled") : t("meetings.unavailable");
    bell.title = event.reminder
      ? t("meetings.reminder_at", { time: reminder.textContent })
      : event.reminder_available ? t("meetings.reminder_off") : t("meetings.no_reminder");
  }

  bell.onclick = async () => {
    bell.disabled = cancelButton.disabled = true;
    feedback.textContent = "";
    feedback.classList.remove("error");
    try {
      event.reminder = await setReminder(!event.reminder);
      feedback.textContent = event.reminder ? t("meetings.reminder_on") : t("meetings.reminder_off");
    } catch (error) {
      feedback.classList.add("error");
      if (error instanceof ApiError && error.status === 404) {
        event.reminder_available = false;
        event.reminder = null;
        feedback.textContent = t("meetings.reminder_unavailable");
      } else {
        feedback.textContent = t("meetings.reminder_error");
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
  refresh.setAttribute("aria-label", t("meetings.refresh"));
  refresh.append(icon("refresh", 19));
  const header = element("div", undefined, { class: "agenda-title" });
  const actions = element("div", undefined, { class: "agenda-actions" });
  const add = button(t("meetings.set_terms"), "primary glass-button agenda-add");
  add.setAttribute("aria-label", t("meetings.set_meeting_terms"));
  add.onclick = openEditor;
  const quickAdd = button("", "primary glass-button agenda-quick-add");
  quickAdd.append(icon("plus", 28));
  quickAdd.setAttribute("aria-label", t("meetings.set_meeting_terms"));
  quickAdd.onclick = openEditor;
  const status = element("p", undefined, { class: "muted", role: "status" });
  actions.append(refresh, add);
  header.append(element("h1", t("meetings.title")), actions, status);
  const body = element("div", undefined, { class: "agenda-layout" });
  const dialog = element("dialog", undefined, {
    class: "confirmation meeting-confirmation",
    "aria-labelledby": "meeting-cancel-title",
    "aria-describedby": "meeting-cancel-details meeting-cancel-body",
  });
  const dialogContent = element("div", undefined, { class: "dialog-content" });
  const details = element("p", undefined, { id: "meeting-cancel-details" });
  const dialogError = element("p", undefined, { class: "feedback error", role: "alert" });
  const dialogActions = element("div", undefined, { class: "actions dialog-actions" });
  const keep = button(t("meetings.keep"));
  keep.autofocus = true;
  const confirm = button(t("meetings.cancel"), "secondary error");
  dialogActions.append(keep, confirm);
  dialogContent.append(
    element("h2", t("meetings.cancel_title"), { id: "meeting-cancel-title" }),
    details,
    element("p", t("meetings.cancel_body"), { id: "meeting-cancel-body" }),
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
  let openingEditor = false;
  let cancelOpener: HTMLButtonElement | undefined;

  function openEditor(): void {
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) {
      edit();
    } else if (!openingEditor) {
      openingEditor = true;
      window.setTimeout(() => {
        openingEditor = false;
        if (!panel.hidden) edit();
      }, 240);
    }
  }

  function showCount(): void {
    status.textContent = t("meetings.count", { count: events.length, timezone: zone });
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
  dialog.onclose = () => {
    if (dialog.open) return;
    if (cancelOpener?.isConnected) cancelOpener.focus({ preventScroll: true });
    cancelOpener = undefined;
  };

  function confirmCancellation(event: Meeting, opener: HTMLButtonElement): void {
    cancelOpener = opener;
    const name = event.title || event.place || t("meetings.default_title");
    details.replaceChildren(
      element("strong", name),
      element("br"),
      `${day(event.start, zone)} · ${meetingTimes(event.start, event.end, zone)}`,
    );
    dialogError.textContent = "";
    confirm.onclick = async () => {
      keep.disabled = confirm.disabled = true;
      dialogError.textContent = "";
      let message = t("meetings.cancelled");
      try {
        await mutate(() => api.cancelMeeting(event.id));
      } catch (error) {
        if (!(error instanceof ApiError && error.status === 404)) {
          dialogError.textContent = t("meetings.cancel_error");
          return;
        }
        message = t("meetings.missing");
      } finally {
        keep.disabled = confirm.disabled = false;
        if (dialogError.textContent) confirm.focus();
      }
      dialog.close();
      events = events.filter(meeting => meeting.id !== event.id);
      render();
      status.textContent = t("meetings.remaining", { message, count: events.length });
      refresh.focus({ preventScroll: true });
    };
    dialog.showModal();
  }

  const filters = element("div", undefined, { class: "week-filter", role: "group", "aria-label": t("meetings.period") });
  const filterButtons = new Map<Week, HTMLButtonElement>();
  for (const [key, label] of [["all", t("meetings.all")], ["this", t("meetings.this_week")], ["next", t("meetings.next_week")]] as const) {
    const tab = button(label, "text-button");
    tab.setAttribute("aria-pressed", String(key === week));
    tab.onclick = () => {
      if (week === key) return;
      filterButtons.get(week)?.setAttribute("aria-pressed", "false");
      week = key;
      tab.setAttribute("aria-pressed", "true");
      render();
    };
    filterButtons.set(key, tab);
    filters.append(tab);
  }
  filters.hidden = true;
  header.after(filters);

  function render(): void {
    const now = new Date();
    const [first, ...rest] = filterMeetings(events, zone, week, now);
    const meetingCard = (event: Meeting, featured: boolean) => card(
      event, zone, now, featured,
      opener => confirmCancellation(event, opener),
      async enabled => (await mutate(() => api.setMeetingReminder(event.id, enabled))).reminder,
    );
    filters.hidden = false;
    body.replaceChildren();
    if (!first) {
      body.append(element("p", t("meetings.empty"), { class: "notice agenda-empty" }));
      return;
    }
    body.append(meetingCard(first, true));
    if (!rest.length) return;
    const agenda = element("div", undefined, { class: "agenda-list" });
    body.append(agenda);
    const featuredDay = dayChoices(zone, new Date(first.start))[0];
    let previous = "";
    let group = element("div");
    for (const event of rest) {
      const key = dayChoices(zone, new Date(event.start))[0];
      if (previous !== key) {
        const [label, date] = dateLabel(event.start, zone, now);
        const heading = element("h2", label);
        heading.classList.toggle("agenda-same-day", key === featuredDay);
        heading.append(element("small", date));
        group = element("div", undefined, { class: "agenda-group" });
        agenda.append(heading, group);
        previous = key;
      }
      group.append(meetingCard(event, false));
    }
  }

  async function load(): Promise<void> {
    if (writes || dialog.open) return;
    const current = ++revision;
    refresh.disabled = true;
    status.textContent = t("meetings.loading");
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
      if (statusCode === 401 || statusCode === 403) {
        filters.hidden = true;
        body.replaceChildren();
      }
      if (statusCode === 401) {
        status.textContent = t("meetings.reopen");
      } else if (statusCode === 403) {
        status.textContent = t("meetings.access_required");
      } else if (error instanceof InvalidApiResponse) {
        status.textContent = error.message;
      } else {
        status.textContent = body.hasChildNodes()
          ? t("meetings.refresh_error")
          : t("meetings.load_error");
      }
    } finally {
      if (current === revision) refresh.disabled = false;
    }
  }

  refresh.onclick = () => void load();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !panel.hidden) void load();
  });
  return { panel, quickAdd, load };
}
