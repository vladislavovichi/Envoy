import { ApiClient, ApiError, type AdminSettings, type SummarySettings } from "./api";
import type { DraftStore } from "./draft";
import { button, disclosure, element, field } from "./editor";
import type { TelegramStore } from "./storage";

export function adminConfiguration(api: ApiClient, accessLost: () => void) {
  const placeholder = element("div", undefined, { class: "admin-configuration", hidden: "" });
  const message = element("p", undefined, { class: "notice", role: "status" });
  const retry = button("Повторить");
  placeholder.append(message, retry);

  async function load(): Promise<void> {
    if (!placeholder.isConnected || retry.disabled) return;
    placeholder.hidden = false;
    retry.hidden = retry.disabled = true;
    message.textContent = "Загружаем настройки…";
    try {
      const { settings, metrics } = adminPanels(api, await api.adminSettings(), accessLost);
      placeholder.replaceWith(settings, metrics);
    } catch (error) {
      if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
        accessLost();
      } else {
        message.textContent = "Не удалось загрузить настройки бота.";
        retry.hidden = false;
      }
    } finally {
      retry.disabled = false;
    }
  }

  retry.onclick = () => void load();
  return { placeholder, load };
}

function adminPanels(api: ApiClient, initial: AdminSettings, accessLost: () => void) {
  const settings = disclosure("Настройки бота");
  const metrics = disclosure("Метрики");
  const status = element("p", undefined, { class: "notice", role: "status" });
  const form = element("form", undefined, { class: "admin-form" });
  const enabled = element("input", undefined, { id: "summary-enabled", type: "checkbox" });
  const toggle = element("label", undefined, { class: "admin-toggle" });
  toggle.append(enabled, document.createTextNode("Отправлять сводку каждый день"));
  const schedule = element("select", undefined, { id: "summary-hour" });
  for (let hour = 0; hour < 24; hour++) {
    schedule.append(element("option", String(hour).padStart(2, "0") + ":00", { value: String(hour) }));
  }
  const timezone = element("p", undefined, { class: "muted" });
  const save = button("Сохранить", "primary");
  save.type = "submit";
  form.append(
    element("h2", "Ежедневная сводка"), toggle, field("Время отправки", schedule), timezone, save, status,
  );
  settings.append(form);
  if (initial.caila) settings.append(cailaModelForm(api, initial.caila, accessLost));
  let current = initial;

  function changes(): Partial<SummarySettings> {
    const patch: Partial<SummarySettings> = {};
    if (enabled.checked !== current.summary_enabled) patch.summary_enabled = enabled.checked;
    if (Number(schedule.value) !== current.summary_hour) patch.summary_hour = Number(schedule.value);
    return patch;
  }

  function updateSave(): void {
    schedule.disabled = !enabled.checked;
    save.disabled = Object.keys(changes()).length === 0;
  }

  function render(state: AdminSettings): void {
    current = state;
    enabled.checked = state.summary_enabled;
    schedule.value = String(state.summary_hour);
    timezone.textContent = `Часовой пояс сервера · ${state.summary_timezone}`;
    updateSave();
  }

  if (initial.grafana_auth_proxy) {
    const open = button("Открыть Grafana", "admin-grafana primary");
    const feedback = element("p", undefined, { class: "notice", role: "status" });
    metrics.append(open, feedback);
    open.onclick = async () => {
      const tab = window.open("about:blank", "_blank");
      if (tab) tab.opener = null;
      open.disabled = true;
      feedback.textContent = "";
      try {
        const { url } = await api.grafanaLogin();
        if (tab && !tab.closed) tab.location.replace(url);
        else window.location.assign(url);
      } catch (error) {
        tab?.close();
        if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
          accessLost();
        } else {
          feedback.textContent = "Не удалось открыть Grafana. Попробуйте ещё раз.";
        }
      } finally {
        open.disabled = false;
      }
    };
  } else if (initial.grafana_url) {
    metrics.append(element("a", "Открыть Grafana", {
      href: initial.grafana_url, class: "admin-grafana primary", target: "_blank",
      rel: "noopener noreferrer",
    }));
  } else {
    metrics.append(element("p", "Адрес Grafana не задан.", { class: "muted" }));
  }

  enabled.onchange = schedule.onchange = () => {
    status.textContent = "";
    updateSave();
  };
  form.onsubmit = async (event) => {
    event.preventDefault();
    const patch = changes();
    if (save.disabled) return;
    enabled.disabled = schedule.disabled = save.disabled = true;
    status.textContent = "Сохраняем настройки…";
    try {
      render(await api.updateAdminSettings(patch));
      status.textContent = "Настройки сохранены.";
    } catch (error) {
      if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
        accessLost();
      } else {
        status.textContent = "Не удалось сохранить изменения. Попробуйте ещё раз.";
      }
    } finally {
      enabled.disabled = false;
      updateSave();
    }
  };
  render(initial);
  return { settings, metrics };
}

function cailaModelForm(api: ApiClient, initial: NonNullable<AdminSettings["caila"]>, accessLost: () => void) {
  const form = element("form", undefined, { class: "admin-form" });
  const select = element("select", undefined, { id: "caila-model" });
  for (const model of initial.available) {
    select.append(element("option", model, { value: model }));
  }
  let current = initial.model;
  select.value = current;
  select.disabled = initial.available.length < 2;
  const save = button("Сохранить модель", "primary");
  save.type = "submit";
  save.disabled = true;
  const status = element("p", undefined, { class: "notice", role: "status" });
  form.append(field("Модель Caila", select), save, status);
  select.onchange = () => {
    status.textContent = "";
    save.disabled = select.value === current;
  };
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (save.disabled) return;
    select.disabled = save.disabled = true;
    status.textContent = "Сохраняем модель…";
    try {
      current = (await api.updateCailaModel(select.value)).model;
      select.value = current;
      status.textContent = "Новые запросы будут использовать выбранную модель.";
    } catch (error) {
      if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
        accessLost();
      } else {
        status.textContent = "Не удалось сохранить модель. Попробуйте ещё раз.";
      }
    } finally {
      select.disabled = false;
      save.disabled = select.value === current;
    }
  };
  return form;
}

export function adminDeviceReset(secure: TelegramStore, device: TelegramStore, drafts: DraftStore): HTMLElement {
  const section = disclosure("Данные на этом устройстве");
  const content = element("div", undefined, { class: "disclosure-content" });
  const reset = button("Удалить ключ и черновики", "secondary error");
  content.append(reset);

  const dialog = element("dialog", undefined, { class: "confirmation", "aria-labelledby": "device-reset-title" });
  const box = element("div", undefined, { class: "dialog-content" });
  const message = element("p", undefined, { class: "feedback", role: "status" });
  const actions = element("div", undefined, { class: "actions dialog-actions" });
  const back = button("Отмена");
  const submit = button("Удалить", "secondary error");
  actions.append(back, submit);
  box.append(
    element("h2", "Удалить ключ и черновики?", { id: "device-reset-title" }),
    element("p", "Telegram удалит ключ подписи и черновики с этого устройства. Чтобы снова подписывать условия здесь, может понадобиться резервный код."),
    message,
    actions,
  );
  dialog.append(box);
  section.append(content, dialog);

  let started = false;
  let remaining = [
    { store: secure, label: "ключей" },
    { store: device, label: "черновиков" },
  ];
  reset.onclick = () => {
    dialog.showModal();
    back.focus();
  };
  back.onclick = () => {
    if (started) location.reload();
    else dialog.close();
  };
  dialog.oncancel = event => {
    if (started) event.preventDefault();
  };
  submit.onclick = async () => {
    started = back.disabled = submit.disabled = true;
    message.classList.remove("error");
    message.textContent = "Удаляем данные…";
    await drafts.waitForWrites();
    const results = await Promise.allSettled(remaining.map(({ store }) => store.clear()));
    remaining = remaining.filter((_, index) => results[index]?.status === "rejected");
    message.classList.toggle("error", remaining.length > 0);
    message.textContent = remaining.length
      ? `Telegram не подтвердил удаление ${remaining.map(({ label }) => label).join(" и ")}. Обновите Telegram и попробуйте ещё раз.`
      : "Ключи и черновики удалены с этого устройства.";
    submit.hidden = remaining.length === 0;
    submit.disabled = false;
    submit.textContent = "Повторить удаление";
    back.textContent = "Обновить Mini App";
    back.disabled = false;
    back.focus();
  };
  return section;
}
