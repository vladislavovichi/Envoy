import { appendMessage, dateLocale, locale, t } from "./locale";
import { ApiClient, ApiError, type ActiveStatus, type CalendarStatus, type MeetingPreferences } from "./api";
import { adminConfiguration, adminDeviceReset } from "./admin";
import { adminAccess } from "./admin-access";
import { MiniApp, SIGNING_UNAVAILABLE, type PendingConfirmation } from "./app";
import { icon } from "./icons";
import { meetingsPanel } from "./meetings";
import { calendarSyncControl, showCalendar } from "./calendar";
import { createRecovery, OwnerKey } from "./crypto";
import { DraftStore } from "./draft";
import { playGlint } from "./dom";
import { button, disclosure, element, meetingEditor } from "./editor";
import { buildMandate, readMeetingMandate, type MeetingState } from "./mandate";
import { calendarFreePeriods, dayChoices, isPastWeekSlot, minuteLabel, weekStart } from "./schedule";
import { StorageUnavailable } from "./storage";
import { stores, webApp } from "./telegram";
import { systemStatusPanel } from "./system-status";
import { trackVisualViewport } from "./viewport";

const DEFAULTS: MeetingState = {
  slots: [],
  timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
  places: [],
  excluded: [],
  time_weight: 50,
  reservation: 0.4,
  max_rounds: 6,
  confirm_before_agreeing: true,
  private_calendar: false,
  deposit_stars: 0,
};

const DATE = new Intl.DateTimeFormat(dateLocale, { dateStyle: "long", timeStyle: "short", timeZone: "UTC" });
const LOCAL_DATE = new Intl.DateTimeFormat(dateLocale, { dateStyle: "long", timeStyle: "short" });
const DAY = new Intl.DateTimeFormat(dateLocale, { dateStyle: "long" });

function explain(error: unknown): string {
  if (error instanceof StorageUnavailable) {
    return error.area === "SecureStorage" && error.code === "UNSUPPORTED"
      ? SIGNING_UNAVAILABLE
      : t("app.storage_unavailable");
  }
  if (error instanceof ApiError) {
    if (error.reason === "subscription_required") {
      return t("app.edit_subscription");
    }
    if (error.status === 401 || error.status === 403) {
      return t("app.reopen");
    }
    if (error.status >= 500) {
      return t("app.unavailable");
    }
    const messages: Record<string, string> = {
      bad_recovery: t("app.recovery_invalid"),
      recovery_exists: t("app.recovery_exists"),
      stale_key: t("app.stale_key"),
      already_enrolled: t("app.already_enrolled"),
      invalid_mandate: t("app.invalid_terms"),
      challenge_expired: t("app.expired_signature"),
      stale_version: t("app.stale_terms"),
    };
    return messages[error.reason] ?? t("app.action_error");
  }
  if (error instanceof TypeError) return t("app.network_error");
  return error instanceof Error ? error.message : t("app.retry_hint");
}

function formatDate(value: string, formatter: Intl.DateTimeFormat): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : formatter.format(date);
}

function review(state: MeetingState): HTMLElement {
  const node = element("dl", undefined, { class: "review" });
  const row = (label: string, values: string[]) => {
    node.append(element("dt", label));
    const details = element("dd");
    if (values.length === 1) {
      details.textContent = values[0]!;
    } else {
      const list = element("ol");
      list.append(...values.map((value) => element("li", value)));
      details.append(list);
    }
    node.append(details);
  };
  if (state.calendar_schedule) {
    const { weekdays, start_minute, end_minute } = state.calendar_schedule;
    const day = new Intl.DateTimeFormat(dateLocale, { weekday: "short", timeZone: "UTC" });
    row(t("app.review_when"), [
      t("calendar.free_next_week"),
      `${weekdays.map(index => day.format(new Date(Date.UTC(2026, 11, 21 + index)))).join(", ")} · ${minuteLabel(start_minute)}–${minuteLabel(end_minute)}`,
    ]);
  } else row(t("app.review_when"), state.slots.map((slot) => {
    const [start, end] = slot.split("/");
    return end ? `${formatDate(`${start}Z`, DATE)} — ${end.includes("T") ? formatDate(`${end}Z`, DATE) : end}` : formatDate(`${start}Z`, DATE);
  }));
  row(t("common.timezone"), [state.timezone]);
  row(t("common.where"), state.places);
  row(t("app.validity"), [state.keep_across_weeks || state.calendar_schedule ? t("app.until_replaced") : t("app.until_monday")]);
  if (state.excluded.length) row(t("common.excluded_places"), state.excluded);

  row(t("app.confirmation"), [state.confirm_before_agreeing ? t("app.manual") : t("app.auto")]);
  row(t("app.schedule"), [state.private_calendar ? t("app.hidden_schedule") : t("app.visible_schedule")]);
  if (state.deposit_stars) row(t("common.deposit"), [`${state.deposit_stars} Stars`]);
  const result = element("div");
  const extra = disclosure(t("app.negotiation_parameters"));
  extra.append(
    element("p", t("app.weighting", { time: state.time_weight, place: 100 - state.time_weight })),
    element("p", t("app.limits", { score: state.reservation, rounds: state.max_rounds })),
  );
  extra.open = state.time_weight !== DEFAULTS.time_weight || state.reservation !== DEFAULTS.reservation
    || state.max_rounds !== DEFAULTS.max_rounds;
  result.append(node, extra);
  return result;
}

function activeChoices(mandate: NonNullable<ActiveStatus["mandate"]>, calendar?: CalendarStatus): HTMLElement | null {
  const issues = mandate.body.issues;
  if (!Array.isArray(issues)) return null;
  const node = element("div", undefined, { class: "active-choices" });
  const state = readMeetingMandate(mandate.body, DEFAULTS.timezone);
  for (const [id, label] of [["time", t("app.review_when")], ["place", t("common.where")]]) {
    if (id === "time" && state?.calendar_schedule) {
      const { weekdays, start_minute, end_minute } = state.calendar_schedule;
      const day = new Intl.DateTimeFormat(dateLocale, { weekday: "short", timeZone: "UTC" });
      const group = element("div");
      group.append(element("strong", t("calendar.source")),
        element("p", `${weekdays.map(index => day.format(new Date(Date.UTC(2026, 11, 21 + index)))).join(", ")} · ${minuteLabel(start_minute)}–${minuteLabel(end_minute)}`));
      if (calendar?.connected && calendar.complete && calendar.checked_at) {
        const format = new Intl.DateTimeFormat(dateLocale, { timeZone: state.timezone, dateStyle: "medium", timeStyle: "short" });
        const lower = Date.parse(calendar.checked_from ?? calendar.checked_at);
        const upper = calendar.checked_until ? Date.parse(calendar.checked_until) : lower + 7 * 86400000;
        const free = calendarFreePeriods(state.calendar_schedule, state.timezone, [...(calendar.busy_intervals ?? []), ...(calendar.reserved_intervals ?? [])])
          .map(([start, end]) => [Math.max(start, lower), Math.min(end, upper)] as const)
          .filter(([start, end]) => end > start);
        const list = element("ul");
        list.append(...free.map(([start, end]) => element("li", format.formatRange(new Date(start), new Date(end)))));
        group.append(element("strong", t("calendar.free_next_week")), free.length ? list : element("p", t("calendar.no_free")));
      } else {
        group.append(element("p", t("calendar.exact_required"), { class: "muted" }));
      }
      node.append(group);
      continue;
    }
    const issue = issues.find((issue: unknown) =>
      issue && typeof issue === "object" && "id" in issue && issue.id === id && "choices" in issue,
    );
    const choices: unknown = issue?.choices;
    if (!Array.isArray(choices)) continue;
    const values = choices.flatMap((choice, index) => {
      if (typeof choice !== "string") return [];
      if (id !== "time") return [choice];
      const end: unknown = Array.isArray(issue.ends) ? issue.ends[index] : undefined;
      const start = formatDate(choice, LOCAL_DATE);
      return [typeof end === "string" ? `${start} — ${formatDate(end, LOCAL_DATE)}` : start];
    });
    if (!values.length) continue;
    const group = element("div");
    const list = element("ul");
    list.append(...values.map((value) => element("li", value)));
    group.append(element("strong", label), list);
    node.append(group);
  }
  return node.childElementCount ? node : null;
}

function statusText(status: ActiveStatus): string {
  if (!status.mandate) return t("app.no_terms");
  const signer = status.mandate.attestation === "owner" ? t("app.signed_by_you") : t("app.signed_by_envoy");
  return t("app.version", { version: status.mandate.version, signer });
}

async function start(root: HTMLElement): Promise<void> {
  document.documentElement.lang = locale;
  trackVisualViewport();
  const telegram = webApp();
  const theme = () => {
    const scheme = telegram?.colorScheme;
    if (scheme === "light" || scheme === "dark") document.documentElement.dataset.theme = scheme;
  };
  theme();
  telegram?.onEvent?.("themeChanged", theme);
  telegram?.ready();
  root.addEventListener("click", event => {
    const surface = (event.target as Element).closest<HTMLElement>(".glass-button");
    if (surface) playGlint(surface);
  });

  const calendar = location.hash === "#calendar";
  if (!telegram?.initData) {
    const title = calendar ? t("common.calendar") : t("app.editor_title");
    page(root, title, t("app.open_from_chat"));
    return;
  }
  if (telegram.isVersionAtLeast("7.7")) telegram.disableVerticalSwipes?.();

  const api = new ApiClient(location.origin, telegram.initData, (input, init) => fetch(input, init));
  if (calendar) {
    const { content, loading } = page(root, t("common.calendar"), t("common.loading_connection"));
    await showCalendar(content, loading, api);
    return;
  }

  const editor = element("div", undefined, { class: "app-screen" });
  const viewport = element("div", undefined, { class: "app-views" });
  const shell = element("div", undefined, { class: "app-shell" });
  const { secure, device } = stores(telegram);
  const drafts = new DraftStore(device, secure);
  const entry = new URLSearchParams(location.search).get("view");
  let editorLoad: Promise<(() => Promise<void>) | undefined> | undefined;
  async function openEditor(): Promise<void> {
    if (editorLoad) {
      const refreshPreferences = await editorLoad;
      await refreshPreferences?.();
      return;
    }
    editorLoad = showEditor(editor, api, new OwnerKey(secure), drafts, device.available, () => {
      editorLoad = undefined;
      void openEditor();
    });
    await editorLoad;
  }
  const tabs = element("nav", undefined, { class: "app-tabs", "aria-label": t("app.navigation") });
  const profile = element("section", undefined, { class: "content profile-panel" });
  const user = telegram.initDataUnsafe?.user;
  const name = [user?.first_name, user?.last_name].filter(Boolean).join(" ");
  const initials = [user?.first_name, user?.last_name]
    .map(part => Array.from(part?.trim() ?? "")[0]).join("").toUpperCase();
  const identity = element("div", undefined, { class: "profile-identity" });
  const avatar = element("span", initials, { class: "profile-avatar", "aria-hidden": "true" });
  if (!initials) avatar.append(icon("person", 24));
  const account = element("div");
  account.append(element("h2", name || t("common.telegram_user")));
  if (user?.username) account.append(element("p", "@" + user.username, { class: "muted" }));
  identity.append(avatar, account);
  const business = disclosure(t("app.business_title"));
  const businessContent = element("div", undefined, { class: "disclosure-content" });
  const commands = element("p");
  appendMessage(commands, "app.business_steps", {
    manage: element("strong", t("app.business_manage")),
    start: element("strong", t("app.business_start")),
    stop: element("strong", t("app.business_stop")),
  });
  const shortcuts = element("p");
  appendMessage(shortcuts, "app.quick_commands", {
    start: element("code", "/envoy"),
    stop: element("code", "/stop"),
  });
  businessContent.append(
    element("p", t("app.business_setup")),
    commands,
    shortcuts,
  );
  business.append(businessContent);
  const subscription = disclosure(t("app.subscription"));
  const subscriptionContent = element("div", undefined, { class: "disclosure-content" });
  const status = element("p", t("app.checking_subscription"), { role: "status" });
  const pay = button(t("app.test_payment"), "primary");
  pay.hidden = true;
  const retrySubscription = button(t("common.retry"));
  retrySubscription.hidden = true;
  subscriptionContent.append(status, pay, retrySubscription);
  subscription.append(subscriptionContent);
  async function loadSubscription(activate = false): Promise<void> {
    pay.disabled = true;
    retrySubscription.hidden = true;
    try {
      const state = activate ? await api.paySubscription() : await api.subscription();
      pay.hidden = state.included || state.active;
      if (state.included) {
        status.textContent = t("app.access_active");
      } else if (state.active && state.expires_at) {
        status.textContent = t("app.subscription_active", { date: formatDate(state.expires_at, DAY) });
      } else {
        status.textContent = t("app.subscription_price", { price: state.price });
        pay.textContent = t("app.test_payment_amount", { price: state.price });
      }
      if (activate && await editorLoad === undefined) editorLoad = undefined;
    } catch (error) {
      status.textContent = explain(error);
      retrySubscription.hidden = !pay.hidden;
    } finally {
      pay.disabled = false;
    }
  }
  subscription.ontoggle = () => {
    if (!subscription.open) return;
    subscription.ontoggle = null;
    void loadSubscription();
  };
  pay.onclick = () => void loadSubscription(true);
  retrySubscription.onclick = () => void loadSubscription();
  const connection = disclosure(t("common.calendar"));
  const connectionContent = element("div", undefined, { class: "disclosure-content" });
  connection.append(connectionContent);
  connection.ontoggle = () => {
    if (!connection.open) return;
    connection.ontoggle = null;
    const loading = element("p", t("common.loading_connection"), { role: "status", class: "notice" });
    connectionContent.append(loading);
    void showCalendar(connectionContent, loading, api);
  };
  profile.append(element("h1", t("app.profile"), { class: "page-header" }), identity, business, subscription, connection);
  const meetings = meetingsPanel(api, () => {
    select(editor);
    const heading = editor.querySelector("h1");
    if (heading) {
      heading.tabIndex = -1;
      heading.focus({ preventScroll: true });
    }
  });
  const views: { label: string; panel: HTMLElement; tab: HTMLButtonElement; scrollTop: number }[] = [];
  let selected: typeof views[number] | undefined;
  let openAdmin: (() => void) | undefined;

  function addView(label: string, panel: HTMLElement, symbol: Parameters<typeof icon>[0]): void {
    const tab = button(label, "text-button");
    tab.prepend(icon(symbol));
    tab.setAttribute("aria-pressed", "false");
    tab.onclick = () => select(panel);
    tabs.append(tab);
    panel.hidden = true;
    viewport.append(panel);
    views.push({ label, panel, tab, scrollTop: 0 });
  }

  function select(panel: HTMLElement): void {
    const next = views.find(view => view.panel === panel);
    if (!next || next === selected) return;
    const scroller = getComputedStyle(viewport).overflowY === "auto" ? viewport : shell;
    if (selected) selected.scrollTop = scroller.scrollTop;
    selected = next;
    for (const view of views) {
      const active = view.panel === panel;
      view.panel.hidden = !active;
      view.tab.setAttribute("aria-pressed", String(active));
      if (active) document.title = `Envoy · ${view.label}`;
    }
    meetings.quickAdd.hidden = panel !== meetings.panel;
    scroller.scrollTop = next.scrollTop;
    if (panel === editor) void openEditor();
    if (panel === meetings.panel) void meetings.load();
    if (panel === adminPanel) openAdmin?.();
  }

  meetings.quickAdd.hidden = true;
  shell.append(tabs, viewport, meetings.quickAdd);
  root.replaceChildren(shell);
  addView(t("app.meetings"), meetings.panel, "calendar");
  addView(t("app.terms"), editor, "tune");
  addView(t("app.profile"), profile, "person");
  const adminPanel = element("section", undefined, { class: "content admin-panel" });
  let revision = 0;
  function accessLost(): void {
    revision++;
    const index = views.findIndex(view => view.panel === adminPanel);
    if (index < 0) return;
    views.splice(index, 1)[0]?.tab.remove();
    adminPanel.remove();
    adminPanel.replaceChildren();
    openAdmin = undefined;
    if (selected?.panel === adminPanel) select(meetings.panel);
  }

  async function checkAdmin(): Promise<void> {
    const current = ++revision;
    try {
      await api.checkAdmin();
      if (revision !== current || adminPanel.isConnected) return;
      const system = systemStatusPanel(api, accessLost);
      const configuration = adminConfiguration(api, accessLost);
      const access = adminAccess(api, accessLost);
      openAdmin = () => {
        system.open();
        void configuration.load();
      };
      adminPanel.append(element("h1", t("app.admin_panel"), { class: "page-header" }),
        system.panel, access, configuration.placeholder, adminDeviceReset(secure, device, drafts));
      addView(t("app.admin"), adminPanel, "shield");
      if (!selected && entry === "admin") select(adminPanel);
    } catch (error) {
      if (revision === current && error instanceof ApiError && [401, 403].includes(error.status)) accessLost();
    }
  }

  if (entry !== "admin") {
    select(entry === "editor" || location.hash === "#draft" ? editor : entry === "profile" ? profile : meetings.panel);
  }
  await checkAdmin();
  if (!selected) select(meetings.panel);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    void checkAdmin();
    if (selected?.panel === editor) void openEditor();
    if (selected?.panel === adminPanel) openAdmin?.();
  });
}

function page(root: HTMLElement, title: string, message: string) {
  const content = element("div", undefined, { class: "content" });
  const header = element("header", undefined, { class: "page-header" });
  document.title = `Envoy · ${title}`;
  header.append(element("h1", title));
  const loading = element("p", message, { role: "status", class: "notice" });
  content.append(header, loading);
  root.replaceChildren(content);
  return { content, header, loading };
}

async function showEditor(
  root: HTMLElement,
  api: ApiClient,
  key: OwnerKey,
  drafts: DraftStore,
  draftStorageAvailable: boolean,
  retryLoad: () => void,
): Promise<(() => Promise<void>) | undefined> {
  const { content, header, loading } = page(root, t("app.editor_title"), t("app.loading_terms"));
  const app = new MiniApp(api, key, drafts);
  let initial: ActiveStatus;
  let preferences: MeetingPreferences;
  try {
    [initial, preferences] = await Promise.all([app.init(), api.meetingPreferences()]);
  } catch (error) {
    loading.textContent = explain(error);
    const retry = button(t("app.retry_load"));
    retry.onclick = retryLoad;
    content.append(retry);
    return;
  }

  let displayed = initial.mandate;
  const saved = readMeetingMandate(displayed?.body, DEFAULTS.timezone);
  const previous = readMeetingMandate(initial.previous_schedule ?? undefined, DEFAULTS.timezone);
  let state = { ...DEFAULTS, timezone: previous?.timezone ?? DEFAULTS.timezone };
  let draftProblem = "";
  if (!saved) {
    try {
      state = await app.loadDraft(state);
    } catch {
      draftProblem = t("app.draft_error");
    }
  }

  loading.remove();
  const active = element("div", undefined, { class: "active-status" });
  const activeVersion = element("p");
  const refresh = button(t("app.refresh_status"), "text-button");
  refresh.hidden = true;
  active.append(activeVersion, refresh);
  const activeDetails = disclosure(t("app.active_terms"));
  activeDetails.classList.add("active-details");
  const controls = element("footer", undefined, { class: "action-bar" });
  const controlContent = element("div", undefined, { class: "action-content" });
  const feedback = element("p", draftProblem, { class: "feedback", role: "status" });
  const actions = element("div", undefined, { class: "actions" });
  const save = button(t("app.save_draft"), "text-button");
  const publish = button(t("app.review_terms"), "primary glass-button");
  controlContent.append(feedback, actions);
  controls.append(controlContent);

  function announce(message: string, error = false): void {
    feedback.textContent = message;
    feedback.classList.toggle("error", error);
  }
  announce(draftProblem, Boolean(draftProblem));
  const preferenceFeedback = element("p", undefined, { class: "feedback", role: "status" });
  let syncingPreferences = false;
  let calendar: CalendarStatus = { connected: false };
  let editor = createEditor(saved, previous);
  const calendarSync = calendarSyncControl(api, status => {
    calendar = status;
    editor.setCalendar(status);
    if (displayed?.body.calendar_schedule) {
      const choices = activeChoices(displayed, calendar);
      if (choices) activeDetails.querySelector(".active-choices")?.replaceWith(choices);
    }
  }, () => Boolean(displayed?.body.calendar_schedule || editor.current(true).calendar_schedule));

  function createEditor(mandate: MeetingState | null, history: MeetingState | null) {
    const form = meetingEditor(mandate ?? { ...state, ...preferences }, () => {
      if (feedback.textContent) announce("");
    }, changes => void syncPreferences(changes), mandate, history?.slots);
    form.setPreferences(mandate
      ? {
        auto_meeting_title: preferences.auto_meeting_title,
        default_duration_minutes: preferences.default_duration_minutes,
        minimum_duration_minutes: preferences.minimum_duration_minutes,
        confirmation_timeout_minutes: preferences.confirmation_timeout_minutes,
      }
      : preferences);
    form.setCalendar(calendar);
    form.node.addEventListener("change", event => {
      if ((event.target as HTMLInputElement).id === "calendar-source"
        && (event.target as HTMLInputElement).checked) void calendarSync.refresh();
    });
    form.node.append(preferenceFeedback);
    return form;
  }

  async function syncPreferences(changes?: Partial<MeetingPreferences>): Promise<void> {
    if (syncingPreferences || (changes === undefined && displayed?.body.template === "meeting")) return;
    syncingPreferences = true;
    editor.setPreferencesDisabled(true);
    preferenceFeedback.classList.remove("error");
    preferenceFeedback.textContent = changes ? t("common.settings_saving") : "";
    try {
      preferences = await (changes ? api.updateMeetingPreferences(changes) : api.meetingPreferences());
      editor.setPreferences(changes
        ? Object.fromEntries(Object.keys(changes).map(key => [key, preferences[key as keyof MeetingPreferences]]))
        : preferences);
      preferenceFeedback.textContent = changes ? t("common.settings_saved") : "";
    } catch (error) {
      if (changes) editor.setPreferences(
        Object.fromEntries(Object.keys(changes).map(key => [key, preferences[key as keyof MeetingPreferences]]))
      );
      preferenceFeedback.classList.add("error");
      preferenceFeedback.textContent = changes
        ? t("app.preferences_uncertain", { error: explain(error) })
        : t("app.preferences_error", { error: explain(error) });
    } finally {
      editor.setPreferencesDisabled(false);
      syncingPreferences = false;
    }
  }

  const agent = disclosure(t("app.agent_negotiation"));
  const agentContent = element("div", undefined, { class: "disclosure-content" });
  agent.append(agentContent);
  const dialog = element("dialog", undefined, { "aria-labelledby": "dialog-title", class: "confirmation" });
  const dialogContent = element("div", undefined, { class: "dialog-content" });
  dialog.append(dialogContent);
  dialog.addEventListener("close", () => {
    if (!dialog.open) dialogContent.replaceChildren();
  });
  let busy = false;
  dialog.addEventListener("cancel", (event) => {
    if (busy) event.preventDefault();
  });

  function showDialog(
    title: string,
    body: Node[],
    actionLabel: string,
    run: () => Promise<void>,
  ): void {
    const heading = element("h2", title, { id: "dialog-title", tabindex: "-1" });
    const error = element("p", undefined, { class: "feedback error", role: "alert" });
    const buttons = element("div", undefined, { class: "actions dialog-actions" });
    const close = button(t("common.back"));
    const next = button(actionLabel, "primary");
    close.onclick = () => dialog.close();
    next.onclick = async () => {
      busy = true;
      close.disabled = next.disabled = true;
      next.textContent = t("app.wait");
      error.textContent = "";
      try {
        await run();
      } catch (failure) {
        if (failure instanceof ApiError && failure.reason === "stale_version") {
          dialog.close();
          markStale(explain(failure));
        } else {
          error.textContent = explain(failure);
        }
      } finally {
        busy = false;
        close.disabled = next.disabled = false;
        next.textContent = actionLabel;
        if (dialog.open && dialogContent.contains(next)) next.focus();
      }
    };
    buttons.append(close, next);
    dialogContent.replaceChildren(heading, ...body, error, buttons);
    dialogContent.scrollTop = 0;
    if (!dialog.open) dialog.showModal();
    heading.focus();
  }

  function confirm(
    pending: PendingConfirmation,
    action: string,
    success: string,
    extra: Node[] = [],
    after?: () => Promise<void>,
  ): void {
    showDialog(pending.title, [...pending.details.map((line) => element("p", line)), ...extra], action, async () => {
      const outcome = await app.approve(pending);
      if (!outcome.active) {
        dialog.close();
        markStale(outcome.status === "confirmed"
          ? t("app.signed_refresh")
          : t("app.signature_uncertain"));
        return;
      }
      renderStatus(outcome.active);
      if (outcome.status === "unknown") {
        dialog.close();
        announce(t("app.signature_review"), true);
      } else if (after) {
        await after();
      } else {
        dialog.close();
        announce(success);
      }
    });
  }

  function operation(trigger: HTMLButtonElement, run: () => Promise<void>): void {
    trigger.onclick = async () => {
      trigger.disabled = true;
      try {
        await run();
      } catch (error) {
        if (error instanceof ApiError && error.reason === "stale_version") markStale(explain(error));
        else announce(explain(error), true);
      } finally {
        trigger.disabled = trigger === publish && !refresh.hidden;
      }
    };
  }

  async function withKey(next: () => Promise<void>): Promise<void> {
    if (app.status?.enrolled) {
      if (!(await key.exists())) throw new Error(t("app.owner_key_required"));
      await next();
      return;
    }
    const pending = await app.prepareEnroll();
    confirm(pending, t("app.confirm_key"), "", [
      element("p", t("app.key_hint")),
    ], async () => {
      await next();
    });
  }

  function markStale(message: string): void {
    active.hidden = false;
    activeVersion.textContent = t("app.refresh");
    activeDetails.hidden = true;
    refresh.hidden = false;
    publish.disabled = true;
    agentContent.replaceChildren(element("p", t("app.refresh_access"), { class: "muted" }));
    announce(message, true);
  }

  operation(refresh, async () => {
    const status = await app.init();
    if (status.mandate?.id !== displayed?.id) {
      const replacement = createEditor(
        readMeetingMandate(status.mandate?.body, DEFAULTS.timezone),
        readMeetingMandate(status.previous_schedule ?? undefined, DEFAULTS.timezone),
      );
      editor.node.replaceWith(replacement.node);
      editor = replacement;
    }
    renderStatus(status);
    announce(t("app.refreshed"));
  });

  const security = disclosure(t("common.owner_key"));
  const securityBody = element("div", undefined, { class: "disclosure-content" });
  security.append(securityBody);

  async function setupCode(): Promise<void> {
    if (!await key.exists()) throw new Error(t("app.create_code_device"));
    const backup = await createRecovery();
    const code = element("code", backup.code, { class: "recovery-code", dir: "ltr" });
    showDialog(t("app.save_code_title"), [
      element("p", t("app.save_code_body")),
      code,
      element("p", t("app.save_code_confirm"), { class: "muted" }),
    ], t("app.code_saved"), async () => {
      const challenge = await api.challenge("set_recovery", { public_key: backup.publicKey });
      await api.confirm(challenge.id, await key.signChallenge(challenge));
      dialog.close();
      renderStatus(await app.init());
      announce(t("app.code_active"));
    });
  }

  function recoverOwner(recoveryKey: string): void {
    const input = element("input", undefined, {
      type: "password", autocomplete: "off", autocapitalize: "none", spellcheck: "false",
      placeholder: t("common.recovery_code"), "aria-label": t("common.recovery_code"),
    });
    showDialog(t("app.revoke_owner_title"), [
      element("p", t("app.revoke_owner_body")),
      input,
    ], t("app.revoke_and_replace"), async () => {
      const replacement = await key.stageRecovery(input.value, recoveryKey);
      input.value = "";
      const challenge = await api.challenge("recover_owner", { public_key: replacement.publicKey });
      try {
        await api.confirm(challenge.id, await replacement.sign(challenge.bytes_to_sign));
      } catch (error) {
        if (error instanceof ApiError) throw error;
        dialog.close();
        markStale(t("app.revoke_uncertain"));
        return;
      }
      dialog.close();
      const updated = await app.init();
      renderStatus(updated);
      announce(t("app.owner_revoked"));
      security.open = true;
    });
  }

  function renderSecurity(status: ActiveStatus): void {
    security.hidden = !status.enrolled || app.mode !== "sign";
    securityBody.replaceChildren();
    if (security.hidden) return;
    if (status.recovery_key) {
      const recoveryKey = status.recovery_key;
      const revoke = button(t("app.revoke_with_code"), "secondary error");
      revoke.onclick = () => recoverOwner(recoveryKey);
      securityBody.append(element("p", t("app.recovery_active"), { class: "muted" }), revoke);
    } else {
      const setup = button(t("app.create_code"));
      operation(setup, setupCode);
      securityBody.append(element("p", t("app.recovery_hint")), setup);
    }
  }

  function renderStatus(status: ActiveStatus): void {
    renderSecurity(status);
    refresh.hidden = true;
    publish.disabled = false;
    const { mandate } = status;
    displayed = mandate;
    active.hidden = Boolean(mandate);
    activeVersion.textContent = statusText(status);
    activeDetails.hidden = !mandate;
    activeDetails.replaceChildren(element("summary", t("app.active_terms")));
    if (mandate) {
      activeDetails.append(element("p", statusText(status), { class: "muted" }));
      if (mandate.expires_at) {
        const zone = typeof mandate.body.meeting_timezone === "string" ? mandate.body.meeting_timezone : undefined;
        const expiryFormat = new Intl.DateTimeFormat(dateLocale, { dateStyle: "long", timeStyle: "short", timeZone: zone });
        activeDetails.append(element("p", t("app.expiry", { date: formatDate(mandate.expires_at, expiryFormat) }), { class: "muted" }));
      }
      const choices = activeChoices(mandate, calendar);
      if (choices) activeDetails.append(choices);
      if (app.mode === "sign") {
        const cancel = button(t("app.cancel_terms"), "text-button error");
        operation(cancel, () => withKey(async () => {
          const pending = await app.prepareCancel(mandate);
          const preview = activeChoices(mandate);
          confirm(pending, t("app.cancel_terms"), t("app.terms_cancelled"), preview ? [preview] : []);
        }));
        activeDetails.append(cancel);
      }
    } else {
      activeDetails.open = false;
    }
    const access = status.delegation;
    agent.hidden = !status.mandate && !access;
    const valid = access && access.mandate_id === status.mandate?.id
      && access.version === status.mandate?.version && Date.parse(access.expires_at) > Date.now();
    const label = valid
      ? t("app.agent_access", { version: access.version, date: formatDate(access.expires_at, DAY) })
      : access
        ? t("app.agent_access_expired")
        : t("app.agent_access_missing");
    agentContent.replaceChildren(element("p", label, { class: "muted" }));

    if (app.mode !== "sign") return;
    const meeting = status.mandate?.attestation === "platform"
      ? readMeetingMandate(status.mandate.body, DEFAULTS.timezone) : null;
    const hasPastWeek = meeting?.slots.some(value => isPastWeekSlot(value, weekStart(dayChoices(meeting.timezone)[0])));
    if (status.mandate?.attestation === "platform" && !hasPastWeek) {
      const copy = button(t("app.sign_current"));
      operation(copy, () => withKey(async () => {
        const values = activeChoices(status.mandate!);
        confirm(await app.prepareCopy(), t("app.publish"), t("app.published_signed"), values ? [values] : []);
      }));
      agentContent.append(copy);
    }
    if (status.mandate?.attestation === "owner" && !valid) {
      const grant = button(t("app.allow_agent"));
      operation(grant, () => withKey(async () => {
        confirm(await app.prepare("delegate"), t("app.sign_access"), t("app.access_granted"), [
          element("p", t("app.agent_version", { version: status.mandate!.version })),
        ]);
      }));
      agentContent.append(grant);
    }
    if (access) {
      const revoke = button(t("app.revoke_access"));
      operation(revoke, () => withKey(async () => {
        confirm(await app.prepare("revoke_key"), t("app.confirm_revoke"), t("app.access_revoked"), [
          element("p", t("app.revoked_agent_hint")),
        ]);
      }));
      agentContent.append(revoke);
    }
    if (!status.mandate) {
      agentContent.append(element("p", t("app.sign_terms_first"), { class: "muted" }));
    }
  }

  if (app.mode === "view") {
    content.append(element("p", SIGNING_UNAVAILABLE, { class: "notice" }));
  }
  if (!draftStorageAvailable) {
    content.append(element("p", t("app.no_draft_storage"), { class: "notice" }));
  } else {
    actions.append(save);
    operation(save, async () => {
      const draft = editor.current(true);
      if (![draft.reservation, draft.max_rounds, draft.deposit_stars].every(Number.isFinite)) {
        throw new Error(t("app.numeric_fields"));
      }
      const edited = feedback.textContent;
      await app.saveDraft(draft);
      if (feedback.textContent === edited && JSON.stringify(editor.current(true)) === JSON.stringify(draft)) {
        announce(t("app.draft_saved"));
      }
    });
  }
  if (app.mode === "sign") {
    actions.append(publish);
    operation(publish, async () => {
      if (syncingPreferences) throw new Error(t("app.wait_preferences"));
      editor.check();
      const draft = editor.current();
      let current = displayed;
      buildMandate(draft, current?.body, DEFAULTS.timezone);
      const signDraft = async () => {
        if (current?.expires_at && Date.parse(current.expires_at) <= Date.now()) {
          const status = await app.init();
          if (status.mandate?.id !== current.id && status.mandate) {
            throw new ApiError(409, "stale_version");
          }
          renderStatus(status);
          publish.disabled = true;
          current = status.mandate;
        }
        confirm(await app.preparePublish(draft, current, DEFAULTS.timezone), t("app.publish"), t("app.published"), [review(draft)]);
      };
      if (app.status?.enrolled) {
        await withKey(signDraft);
      } else {
        showDialog(t("app.review_title"), [review(draft)], t("app.create_key_continue"), () => withKey(signDraft));
      }
    });
  }
  renderStatus(initial);
  header.after(calendarSync.node, editor.node, active, activeDetails, security, agent);
  root.append(controls, dialog);
  return syncPreferences;
}

void start(document.getElementById("app")!);
