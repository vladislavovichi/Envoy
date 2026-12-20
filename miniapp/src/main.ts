import { ApiClient, ApiError, type ActiveStatus, type MeetingPreferences } from "./api";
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

const DATE = new Intl.DateTimeFormat("ru", { dateStyle: "long", timeStyle: "short", timeZone: "UTC" });
const LOCAL_DATE = new Intl.DateTimeFormat("ru", { dateStyle: "long", timeStyle: "short" });
const DAY = new Intl.DateTimeFormat("ru", { dateStyle: "long" });

function explain(error: unknown): string {
  if (error instanceof StorageUnavailable && error.area === "SecureStorage" && error.code === "UNSUPPORTED") {
    return SIGNING_UNAVAILABLE;
  }
  if (error instanceof ApiError) {
    if (error.reason === "subscription_required") {
      return "Чтобы изменить условия встречи, оформите подписку в разделе «Профиль».";
    }
    if (error.status === 401 || error.status === 403) {
      return "Снова откройте Mini App из чата с Envoy.";
    }
    if (error.status >= 500) {
      return "Envoy временно недоступен. Попробуйте ещё раз.";
    }
    const messages: Record<string, string> = {
      bad_recovery: "Резервный код неверен или уже использован. Проверьте код и обновите статус.",
      recovery_exists: "Код уже создан. Обновите статус.",
      stale_key: "Ключ изменился. Откройте приложение заново.",
      already_enrolled: "Ключ владельца уже зарегистрирован. Используйте устройство, на котором он был создан.",
      invalid_mandate: "Проверьте время, места и ограничения, затем попробуйте ещё раз.",
      challenge_expired: "Время на подпись истекло. Закройте окно и снова нажмите «Проверить условия».",
      stale_version: "Условия изменились. Обновите статус, чтобы открыть действующую версию.",
    };
    return messages[error.reason] ?? "Не удалось выполнить действие. Обновите статус и попробуйте ещё раз.";
  }
  if (error instanceof TypeError) return "Не удалось связаться с Envoy. Проверьте подключение и попробуйте ещё раз.";
  return error instanceof Error ? error.message : "Попробуйте ещё раз.";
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
  row("Когда", state.slots.map((slot) => {
    const [start, end] = slot.split("/");
    return end ? `${formatDate(`${start}Z`, DATE)} — ${end.includes("T") ? formatDate(`${end}Z`, DATE) : end}` : formatDate(`${start}Z`, DATE);
  }));
  row("Часовой пояс", [state.timezone]);
  row("Где", state.places);
  row("Срок действия", [state.keep_across_weeks ? "До отмены или публикации новых условий" : "До понедельника, 00:00 по часовому поясу встречи"]);
  if (state.excluded.length) row("Исключённые места", state.excluded);

  row("Подтверждение", [state.confirm_before_agreeing ? "Вручную" : "Автоматически по условиям встречи"]);
  row("Расписание", [state.private_calendar ? "Скрыто от собеседника" : "Доступно собеседнику"]);
  if (state.deposit_stars) row("Залог", [`${state.deposit_stars} Stars`]);
  const result = element("div");
  const extra = disclosure("Параметры переговоров");
  extra.append(
    element("p", `Время ${state.time_weight}%, место ${100 - state.time_weight}%`),
    element("p", `Минимальная оценка · ${state.reservation}. Раундов · до ${state.max_rounds}.`),
  );
  extra.open = state.time_weight !== DEFAULTS.time_weight || state.reservation !== DEFAULTS.reservation
    || state.max_rounds !== DEFAULTS.max_rounds;
  result.append(node, extra);
  return result;
}

function activeChoices(mandate: NonNullable<ActiveStatus["mandate"]>): HTMLElement | null {
  const issues = mandate.body.issues;
  if (!Array.isArray(issues)) return null;
  const node = element("div", undefined, { class: "active-choices" });
  for (const [id, label] of [["time", "Когда"], ["place", "Где"]]) {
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
  if (!status.mandate) return "Нет действующих условий";
  const signer = status.mandate.attestation === "owner" ? "ваша подпись" : "подпись Envoy";
  return `Версия ${status.mandate.version} · ${signer}`;
}

async function start(root: HTMLElement): Promise<void> {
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
    const title = calendar ? "Яндекс Календарь" : "Условия встречи";
    page(root, title, "Откройте Mini App из чата с ботом Envoy.");
    return;
  }
  if (telegram.isVersionAtLeast("7.7")) telegram.disableVerticalSwipes?.();

  const api = new ApiClient(location.origin, telegram.initData, (input, init) => fetch(input, init));
  if (calendar) {
    const { content, loading } = page(root, "Яндекс Календарь", "Проверяем подключение…");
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
  const tabs = element("nav", undefined, { class: "app-tabs", "aria-label": "Разделы Envoy" });
  const profile = element("section", undefined, { class: "content profile-panel" });
  const user = telegram.initDataUnsafe?.user;
  const name = [user?.first_name, user?.last_name].filter(Boolean).join(" ");
  const initials = [user?.first_name, user?.last_name]
    .map(part => Array.from(part?.trim() ?? "")[0]).join("").toUpperCase();
  const identity = element("div", undefined, { class: "profile-identity" });
  const avatar = element("span", initials, { class: "profile-avatar", "aria-hidden": "true" });
  if (!initials) avatar.append(icon("person", 24));
  const account = element("div");
  account.append(element("h2", name || "Пользователь Telegram"));
  if (user?.username) account.append(element("p", "@" + user.username, { class: "muted" }));
  identity.append(avatar, account);
  const business = disclosure("Telegram Business");
  const businessContent = element("div", undefined, { class: "disclosure-content" });
  const commands = element("p");
  commands.append("Откройте меню Envoy в верхней панели чата и выберите ",
    element("strong", "Управлять ботом"), ". В личном чате с Envoy нажмите ",
    element("strong", "Согласовать встречу"), " или ", element("strong", "Остановить согласование"), ".");
  const shortcuts = element("p");
  shortcuts.append("В чате отправьте ", element("code", "/envoy"),
    " для запуска или ", element("code", "/stop"),
    " для остановки. Сохраните команды в разделе «Быстрые ответы» в настройках Telegram для бизнеса.");
  businessContent.append(
    element("p", "Откройте настройки Telegram → Telegram для бизнеса → Чат-боты. Добавьте Envoy, выберите чаты и разрешите боту отвечать от вашего имени."),
    commands,
    shortcuts,
  );
  business.append(businessContent);
  const subscription = disclosure("Подписка");
  const subscriptionContent = element("div", undefined, { class: "disclosure-content" });
  const status = element("p", "Проверяем подписку…", { role: "status" });
  const pay = button("Тестовая оплата", "primary");
  pay.hidden = true;
  const retrySubscription = button("Повторить");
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
        status.textContent = "Доступ к Envoy активен.";
      } else if (state.active && state.expires_at) {
        status.textContent = `Подписка активна до ${formatDate(state.expires_at, DAY)}.`;
      } else {
        status.textContent = `${state.price} ₽ в месяц. Сейчас доступна тестовая оплата без списания денег.`;
        pay.textContent = `Тестовая оплата · ${state.price} ₽`;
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
  const connection = disclosure("Яндекс Календарь");
  const connectionContent = element("div", undefined, { class: "disclosure-content" });
  connection.append(connectionContent);
  connection.ontoggle = () => {
    if (!connection.open) return;
    connection.ontoggle = null;
    const loading = element("p", "Проверяем подключение…", { role: "status", class: "notice" });
    connectionContent.append(loading);
    void showCalendar(connectionContent, loading, api);
  };
  profile.append(element("h1", "Профиль", { class: "page-header" }), identity, business, subscription, connection);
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
  addView("Встречи", meetings.panel, "calendar");
  addView("Условия", editor, "tune");
  addView("Профиль", profile, "person");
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
      adminPanel.append(element("h1", "Админ-панель", { class: "page-header" }),
        system.panel, access, configuration.placeholder, adminDeviceReset(secure, device, drafts));
      addView("Админ", adminPanel, "shield");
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
  const { content, header, loading } = page(root, "Условия встречи", "Загружаем условия…");
  const app = new MiniApp(api, key, drafts);
  let initial: ActiveStatus;
  let preferences: MeetingPreferences;
  try {
    [initial, preferences] = await Promise.all([app.init(), api.meetingPreferences()]);
  } catch (error) {
    loading.textContent = explain(error);
    const retry = button("Повторить загрузку");
    retry.onclick = retryLoad;
    content.append(retry);
    return;
  }

  let displayed = initial.mandate;
  const saved = readMeetingMandate(displayed?.body, DEFAULTS.timezone);
  let state = DEFAULTS;
  let draftProblem = "";
  if (!saved) {
    try {
      state = await app.loadDraft(DEFAULTS);
    } catch {
      draftProblem = "Не удалось открыть черновик. Заполните условия заново.";
    }
  }

  loading.remove();
  const active = element("div", undefined, { class: "active-status" });
  const activeVersion = element("p");
  const refresh = button("Обновить статус", "text-button");
  refresh.hidden = true;
  active.append(activeVersion, refresh);
  const activeDetails = disclosure("Действующие условия");
  activeDetails.classList.add("active-details");
  const controls = element("footer", undefined, { class: "action-bar" });
  const controlContent = element("div", undefined, { class: "action-content" });
  const feedback = element("p", draftProblem, { class: "feedback", role: "status" });
  const actions = element("div", undefined, { class: "actions" });
  const save = button("Сохранить черновик", "text-button");
  const publish = button("Проверить условия", "primary glass-button");
  controlContent.append(feedback, actions);
  controls.append(controlContent);

  function announce(message: string, error = false): void {
    feedback.textContent = message;
    feedback.classList.toggle("error", error);
  }
  announce(draftProblem, Boolean(draftProblem));
  const preferenceFeedback = element("p", undefined, { class: "feedback", role: "status" });
  let syncingPreferences = false;
  let editor = createEditor(saved);
  const calendarSync = calendarSyncControl(api);

  function createEditor(mandate: MeetingState | null) {
    const form = meetingEditor(mandate ?? { ...state, ...preferences }, () => {
      if (feedback.textContent) announce("");
    }, changes => void syncPreferences(changes), mandate);
    form.setPreferences(mandate
      ? {
        auto_meeting_title: preferences.auto_meeting_title,
        default_duration_minutes: preferences.default_duration_minutes,
        minimum_duration_minutes: preferences.minimum_duration_minutes,
        confirmation_timeout_minutes: preferences.confirmation_timeout_minutes,
      }
      : preferences);
    form.node.append(preferenceFeedback);
    return form;
  }

  async function syncPreferences(changes?: Partial<MeetingPreferences>): Promise<void> {
    if (syncingPreferences || (changes === undefined && displayed?.body.template === "meeting")) return;
    syncingPreferences = true;
    editor.setPreferencesDisabled(true);
    preferenceFeedback.classList.remove("error");
    preferenceFeedback.textContent = changes ? "Сохраняем настройки…" : "";
    try {
      preferences = await (changes ? api.updateMeetingPreferences(changes) : api.meetingPreferences());
      editor.setPreferences(changes
        ? Object.fromEntries(Object.keys(changes).map(key => [key, preferences[key as keyof MeetingPreferences]]))
        : preferences);
      preferenceFeedback.textContent = changes ? "Настройки сохранены." : "";
    } catch (error) {
      if (changes) editor.setPreferences(
        Object.fromEntries(Object.keys(changes).map(key => [key, preferences[key as keyof MeetingPreferences]]))
      );
      preferenceFeedback.classList.add("error");
      preferenceFeedback.textContent = changes
        ? `Не удалось подтвердить сохранение. ${explain(error)}`
        : `Не удалось обновить настройки. ${explain(error)}`;
    } finally {
      editor.setPreferencesDisabled(false);
      syncingPreferences = false;
    }
  }

  const agent = disclosure("Переговоры между агентами");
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
    const close = button("Назад");
    const next = button(actionLabel, "primary");
    close.onclick = () => dialog.close();
    next.onclick = async () => {
      busy = true;
      close.disabled = next.disabled = true;
      next.textContent = "Подождите…";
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
          ? "Подпись принята. Обновите статус, чтобы увидеть результат."
          : "Не удалось проверить, принята ли подпись. Обновите статус перед повтором.");
        return;
      }
      renderStatus(outcome.active);
      if (outcome.status === "unknown") {
        dialog.close();
        announce("Не удалось проверить, принята ли подпись. Проверьте условия и доступ агента перед повтором.", true);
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
      if (!(await key.exists())) throw new Error("Для подписи используйте устройство, на котором создан ключ владельца.");
      await next();
      return;
    }
    const pending = await app.prepareEnroll();
    confirm(pending, "Подтвердить ключ", "", [
      element("p", "Ключ останется на этом устройстве. После регистрации вы сможете подтвердить действие."),
    ], async () => {
      await next();
    });
  }

  function markStale(message: string): void {
    active.hidden = false;
    activeVersion.textContent = "Обновите статус";
    activeDetails.hidden = true;
    refresh.hidden = false;
    publish.disabled = true;
    agentContent.replaceChildren(element("p", "Обновите статус, чтобы проверить доступ.", { class: "muted" }));
    announce(message, true);
  }

  operation(refresh, async () => {
    const status = await app.init();
    if (status.mandate?.id !== displayed?.id) {
      const replacement = createEditor(readMeetingMandate(status.mandate?.body, DEFAULTS.timezone));
      editor.node.replaceWith(replacement.node);
      editor = replacement;
    }
    renderStatus(status);
    announce("Статус обновлён.");
  });

  const security = disclosure("Ключ владельца");
  const securityBody = element("div", undefined, { class: "disclosure-content" });
  security.append(securityBody);

  async function setupCode(): Promise<void> {
    if (!await key.exists()) throw new Error("Создайте резервный код на устройстве с действующим ключом.");
    const backup = await createRecovery();
    const code = element("code", backup.code, { class: "recovery-code", dir: "ltr" });
    showDialog("Сохраните резервный код", [
      element("p", "Код появится только один раз. Сохраните его в менеджере паролей вне Telegram, чтобы при необходимости заменить ключ владельца."),
      code,
      element("p", "Подтвердите сохранение, чтобы активировать код.", { class: "muted" }),
    ], "Я сохранил код", async () => {
      const challenge = await api.challenge("set_recovery", { public_key: backup.publicKey });
      await api.confirm(challenge.id, await key.signChallenge(challenge));
      dialog.close();
      renderStatus(await app.init());
      announce("Резервный код активирован.");
    });
  }

  function recoverOwner(recoveryKey: string): void {
    const input = element("input", undefined, {
      type: "password", autocomplete: "off", autocapitalize: "none", spellcheck: "false",
      placeholder: "Резервный код", "aria-label": "Резервный код",
    });
    showDialog("Отозвать ключ владельца?", [
      element("p", "Старый ключ перестанет работать. Новый ключ сохранится на этом устройстве. Разрешения агента и ожидающие подписи будут отозваны. Условия встреч сохранятся."),
      input,
    ], "Отозвать и заменить", async () => {
      const replacement = await key.stageRecovery(input.value, recoveryKey);
      input.value = "";
      const challenge = await api.challenge("recover_owner", { public_key: replacement.publicKey });
      try {
        await api.confirm(challenge.id, await replacement.sign(challenge.bytes_to_sign));
      } catch (error) {
        if (error instanceof ApiError) throw error;
        dialog.close();
        markStale("Не удалось проверить, заменён ли ключ. Обновите статус перед повтором.");
        return;
      }
      dialog.close();
      const updated = await app.init();
      renderStatus(updated);
      announce("Старый ключ отозван. Создайте новый резервный код.");
      security.open = true;
    });
  }

  function renderSecurity(status: ActiveStatus): void {
    security.hidden = !status.enrolled || app.mode !== "sign";
    securityBody.replaceChildren();
    if (security.hidden) return;
    if (status.recovery_key) {
      const recoveryKey = status.recovery_key;
      const revoke = button("Отозвать ключ по коду", "secondary error");
      revoke.onclick = () => recoverOwner(recoveryKey);
      securityBody.append(element("p", "Резервный код активен.", { class: "muted" }), revoke);
    } else {
      const setup = button("Создать резервный код");
      operation(setup, setupCode);
      securityBody.append(element("p", "Создайте резервный код на устройстве с ключом. Код поможет восстановить доступ к подписи, если ключ потеряется."), setup);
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
    activeDetails.replaceChildren(element("summary", "Действующие условия"));
    if (mandate) {
      activeDetails.append(element("p", statusText(status), { class: "muted" }));
      if (mandate.expires_at) {
        const zone = typeof mandate.body.meeting_timezone === "string" ? mandate.body.meeting_timezone : undefined;
        const expiryFormat = new Intl.DateTimeFormat("ru", { dateStyle: "long", timeStyle: "short", timeZone: zone });
        activeDetails.append(element("p", `Действуют до ${formatDate(mandate.expires_at, expiryFormat)}`, { class: "muted" }));
      }
      const choices = activeChoices(mandate);
      if (choices) activeDetails.append(choices);
      if (app.mode === "sign") {
        const cancel = button("Отменить условия", "text-button error");
        operation(cancel, () => withKey(async () => {
          const pending = await app.prepareCancel(mandate);
          const preview = activeChoices(mandate);
          confirm(pending, "Отменить условия", "Условия отменены.", preview ? [preview] : []);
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
      ? `Доступ к версии ${access.version} до ${formatDate(access.expires_at, DAY)}.`
      : access
        ? "Доступ агента больше не действует. Выдайте разрешение заново."
        : "У агента пока нет доступа к переговорам.";
    agentContent.replaceChildren(element("p", label, { class: "muted" }));

    if (app.mode !== "sign") return;
    if (status.mandate?.attestation === "platform") {
      const copy = button("Подписать действующие условия");
      operation(copy, () => withKey(async () => {
        const values = activeChoices(status.mandate!);
        confirm(await app.prepareCopy(), "Подписать и опубликовать", "Условия опубликованы с вашей подписью.", values ? [values] : []);
      }));
      agentContent.append(copy);
    }
    if (status.mandate?.attestation === "owner" && !valid) {
      const grant = button("Разрешить переговоры");
      operation(grant, () => withKey(async () => {
        confirm(await app.prepare("delegate"), "Подписать разрешение", "Доступ выдан.", [
          element("p", `Агент сможет вести переговоры по версии ${status.mandate!.version}.`),
        ]);
      }));
      agentContent.append(grant);
    }
    if (access) {
      const revoke = button("Отозвать разрешение");
      operation(revoke, () => withKey(async () => {
        confirm(await app.prepare("revoke_key"), "Подтвердить отзыв доступа", "Доступ отозван.", [
          element("p", "Агент потеряет выданный ему доступ к переговорам."),
        ]);
      }));
      agentContent.append(revoke);
    }
    if (!status.mandate) {
      agentContent.append(element("p", "Сначала подпишите и опубликуйте условия встречи.", { class: "muted" }));
    }
  }

  if (app.mode === "view") {
    content.append(element("p", SIGNING_UNAVAILABLE, { class: "notice" }));
  }
  if (!draftStorageAvailable) {
    content.append(element("p", "В этой версии Telegram черновики не сохраняются.", { class: "notice" }));
  } else {
    actions.append(save);
    operation(save, async () => {
      const draft = editor.current();
      if (![draft.reservation, draft.max_rounds, draft.deposit_stars].every(Number.isFinite)) {
        throw new Error("Заполните числовые поля в настройках или верните их исходные значения.");
      }
      const edited = feedback.textContent;
      await app.saveDraft(draft);
      if (feedback.textContent === edited && JSON.stringify(editor.current()) === JSON.stringify(draft)) {
        announce("Черновик сохранён на устройстве.");
      }
    });
  }
  if (app.mode === "sign") {
    actions.append(publish);
    operation(publish, async () => {
      if (syncingPreferences) throw new Error("Дождитесь сохранения настроек.");
      editor.check();
      const draft = editor.current();
      const current = displayed;
      buildMandate(draft, current?.body, DEFAULTS.timezone);
      const signDraft = async () => {
        confirm(await app.preparePublish(draft, current, DEFAULTS.timezone), "Подписать и опубликовать", "Условия опубликованы.", [review(draft)]);
      };
      if (app.status?.enrolled) {
        await withKey(signDraft);
      } else {
        showDialog("Проверка условий", [review(draft)], "Создать ключ и продолжить", () => withKey(signDraft));
      }
    });
  }
  renderStatus(initial);
  header.after(calendarSync, editor.node, active, activeDetails, security, agent);
  root.append(controls, dialog);
  return syncPreferences;
}

void start(document.getElementById("app")!);
