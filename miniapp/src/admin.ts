import { ApiClient, ApiError, type AdminSettings, type SummarySettings } from "./api";
import { button, element, field } from "./editor";

export function adminPanels(api: ApiClient, initial: AdminSettings, accessLost: () => void) {
  const settings = element("div", undefined, { class: "content" });
  const metrics = element("div", undefined, { class: "content" });
  const status = element("p", undefined, { class: "notice", role: "status" });
  const form = element("form", undefined, { class: "admin-form" });
  const enabled = element("input", undefined, { id: "summary-enabled", type: "checkbox" });
  const toggle = element("label", undefined, { class: "admin-toggle" });
  toggle.append(enabled, document.createTextNode("Отправлять сводку"));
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
  settings.append(element("h1", "Настройки бота", { class: "page-header" }), form);
  metrics.append(element("h1", "Метрики", { class: "page-header" }));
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

  metrics.append(initial.grafana_url
    ? element("a", "Открыть Grafana", {
      href: initial.grafana_url, class: "admin-grafana primary", target: "_blank",
      rel: "noopener noreferrer",
    })
    : element("p", "Ссылка на Grafana пока не настроена.", { class: "muted" }));

  enabled.onchange = schedule.onchange = () => {
    status.textContent = "";
    updateSave();
  };
  form.onsubmit = async (event) => {
    event.preventDefault();
    const patch = changes();
    if (save.disabled) return;
    enabled.disabled = schedule.disabled = save.disabled = true;
    status.textContent = "Сохраняем изменения…";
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
