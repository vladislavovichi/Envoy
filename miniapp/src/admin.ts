import { dateLocale, t } from "./locale";
import { ApiClient, ApiError, type AdminSettings, type SummarySettings } from "./api";
import type { DraftStore } from "./draft";
import { button, disclosure, element, field } from "./editor";
import type { TelegramStore } from "./storage";
import { webApp } from "./telegram";

// Leave time for the browser to redeem Envoy's 60-second ticket.
const GRAFANA_LINK_MAX_AGE_MS = 50_000;

function openGrafana(url: string): void {
  const app = webApp();
  if (app?.openLink) app.openLink(url, { try_browser: "chrome" });
  else window.open(url, "_blank", "noopener,noreferrer");
}

export function adminConfiguration(api: ApiClient, accessLost: () => void) {
  const placeholder = element("div", undefined, { class: "admin-configuration", hidden: "" });
  const message = element("p", undefined, { class: "notice", role: "status" });
  const retry = button(t("common.retry"));
  placeholder.append(message, retry);

  async function load(): Promise<void> {
    if (!placeholder.isConnected || retry.disabled) return;
    placeholder.hidden = false;
    retry.hidden = retry.disabled = true;
    message.textContent = t("admin.loading");
    try {
      const { settings, metrics } = adminPanels(api, await api.adminSettings(), accessLost);
      placeholder.replaceWith(settings, metrics);
    } catch (error) {
      if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
        accessLost();
      } else {
        message.textContent = t("admin.settings_error");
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
  const settings = disclosure(t("admin.settings"));
  const metrics = disclosure(t("admin.metrics"));
  const status = element("p", undefined, { class: "notice", role: "status" });
  const form = element("form", undefined, { class: "admin-form" });
  const enabled = element("input", undefined, { id: "summary-enabled", type: "checkbox" });
  const toggle = element("label", undefined, { class: "admin-toggle" });
  toggle.append(enabled, document.createTextNode(t("admin.enable_summary")));
  const schedule = element("select", undefined, { id: "summary-hour" });
  for (let hour = 0; hour < 24; hour++) {
    schedule.append(element("option", String(hour).padStart(2, "0") + ":00", { value: String(hour) }));
  }
  const timezone = element("p", undefined, { class: "muted" });
  const save = button(t("admin.save"), "primary");
  save.type = "submit";
  form.append(
    element("h2", t("admin.summary")), toggle, field(t("admin.time"), schedule), timezone, save, status,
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
    timezone.textContent = t("admin.server_timezone", { summary_timezone: state.summary_timezone });
    updateSave();
  }

  if (initial.grafana_auth_proxy && initial.grafana_url) {
    const open = button(t("admin.grafana"), "admin-grafana primary");
    const feedback = element("p", undefined, { class: "notice", role: "status" });
    let login: { url: string; validUntil: number } | undefined;
    metrics.append(open, feedback);

    async function prepareLogin(promptToOpen = false): Promise<void> {
      if (open.disabled || (login && Date.now() < login.validUntil)) return;
      const validUntil = Date.now() + GRAFANA_LINK_MAX_AGE_MS;
      login = undefined;
      open.disabled = true;
      feedback.textContent = t("admin.grafana_loading");
      try {
        const { url } = await api.grafanaLogin();
        login = { url, validUntil };
        feedback.textContent = promptToOpen ? t("admin.grafana_ready") : "";
      } catch (error) {
        if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
          accessLost();
        } else {
          feedback.textContent = t("admin.grafana_error");
        }
      } finally {
        open.disabled = false;
      }
    }

    metrics.ontoggle = () => {
      if (metrics.open) void prepareLogin();
    };
    open.onclick = () => {
      if (!login || Date.now() >= login.validUntil) {
        void prepareLogin(true);
        return;
      }
      const { url } = login;
      login = undefined;
      feedback.textContent = "";
      try {
        openGrafana(url);
      } catch {
        feedback.textContent = t("admin.grafana_error");
      }
    };
  } else if (initial.grafana_url) {
    const link = element("a", t("admin.grafana"), {
      href: initial.grafana_url, class: "admin-grafana primary", target: "_blank",
      rel: "noopener noreferrer",
    });
    link.onclick = event => {
      if (!webApp()?.openLink) return;
      event.preventDefault();
      openGrafana(link.href);
    };
    metrics.append(link);
  } else {
    metrics.append(element("p", t("admin.grafana_missing"), { class: "muted" }));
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
    status.textContent = t("common.settings_saving");
    try {
      render(await api.updateAdminSettings(patch));
      status.textContent = t("common.settings_saved");
    } catch (error) {
      if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
        accessLost();
      } else {
        status.textContent = t("admin.save_error");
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
  const save = button(t("admin.save_model"), "primary");
  save.type = "submit";
  save.disabled = true;
  const status = element("p", undefined, { class: "notice", role: "status" });
  form.append(field(t("admin.model"), select), save, status);
  select.onchange = () => {
    status.textContent = "";
    save.disabled = select.value === current;
  };
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (save.disabled) return;
    select.disabled = save.disabled = true;
    status.textContent = t("admin.saving_model");
    try {
      current = (await api.updateCailaModel(select.value)).model;
      select.value = current;
      status.textContent = t("admin.model_saved");
    } catch (error) {
      if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
        accessLost();
      } else {
        status.textContent = t("admin.model_error");
      }
    } finally {
      select.disabled = false;
      save.disabled = select.value === current;
    }
  };
  return form;
}

export function adminDeviceReset(secure: TelegramStore, device: TelegramStore, drafts: DraftStore): HTMLElement {
  const section = disclosure(t("admin.device_storage"));
  const content = element("div", undefined, { class: "disclosure-content" });
  const reset = button(t("admin.remove_device_data"), "secondary error");
  content.append(reset);

  const dialog = element("dialog", undefined, { class: "confirmation", "aria-labelledby": "device-reset-title" });
  const box = element("div", undefined, { class: "dialog-content" });
  const message = element("p", undefined, { class: "feedback", role: "status" });
  const actions = element("div", undefined, { class: "actions dialog-actions" });
  const back = button(t("common.cancel"));
  const submit = button(t("admin.delete"), "secondary error");
  actions.append(back, submit);
  box.append(
    element("h2", t("admin.reset_title"), { id: "device-reset-title" }),
    element("p", t("admin.reset_body")),
    message,
    actions,
  );
  dialog.append(box);
  section.append(content, dialog);

  let started = false;
  let remaining = [
    { store: secure, label: t("admin.deleted_keys") },
    { store: device, label: t("admin.deleted_drafts") },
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
    message.textContent = t("admin.deleting");
    await drafts.waitForWrites();
    const results = await Promise.allSettled(remaining.map(({ store }) => store.clear()));
    remaining = remaining.filter((_, index) => results[index]?.status === "rejected");
    message.classList.toggle("error", remaining.length > 0);
    message.textContent = remaining.length
      ? t("admin.remove_error", { items: new Intl.ListFormat(dateLocale).format(remaining.map(({ label }) => label)) })
      : t("admin.removed");
    submit.hidden = remaining.length === 0;
    submit.disabled = false;
    submit.textContent = t("admin.retry_remove");
    back.textContent = t("admin.reopen_app");
    back.disabled = false;
    back.focus();
  };
  return section;
}
