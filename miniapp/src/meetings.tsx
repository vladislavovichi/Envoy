import { createRoot } from "react-dom/client";
import { InvalidApiResponse } from "./api-validation";
import { t } from "./locale";
import { ApiError, type ApiClient, type Meeting } from "./api";
import { day, filterMeetings, meetingTimes, type Week } from "./meeting-dates";
import { MeetingAgenda } from "./meeting-agenda";
import { icon } from "./icons";
import { button, element } from "./dom";

export { filterMeetings, meetingTimes } from "./meeting-dates";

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
  const agenda = createRoot(body);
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
      cancelOpener = undefined;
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

  async function setReminder(event: Meeting): Promise<{ text: string; error: boolean }> {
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
    events = events.map(meeting => meeting.id === event.id ? { ...meeting, ...changes } : meeting);
    render();
    return feedback;
  }

  function render(): void {
    const now = new Date();
    filters.hidden = false;
    agenda.render(
      <MeetingAgenda
        events={filterMeetings(events, zone, week, now)}
        zone={zone}
        now={now}
        cancel={confirmCancellation}
        setReminder={setReminder}
      />,
    );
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
        agenda.render(null);
      }
      if (statusCode === 401) {
        status.textContent = t("meetings.reopen");
      } else if (statusCode === 403) {
        status.textContent = t("meetings.access_required");
      } else if (error instanceof InvalidApiResponse) {
        status.textContent = error.message;
      } else {
        status.textContent = !filters.hidden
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
