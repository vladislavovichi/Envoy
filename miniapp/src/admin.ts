import { ApiClient, ApiError, type AdminSettings, type SummarySettings } from "./api";
import { button, element, field } from "./editor";

export async function showAdmin(content: HTMLElement, status: HTMLElement, api: ApiClient): Promise<void> {
  const tabs = element("nav", undefined, { class: "admin-tabs", "aria-label": "Разделы админ-панели" });
  const settingsTab = button("Настройки", "text-button");
  const metricsTab = button("Метрики", "text-button");
  const settings = element("section", undefined, { class: "section", "aria-label": "Настройки" });
  const metrics = element("section", undefined, { class: "section", "aria-label": "Метрики" });
  const retry = button("Повторить", "secondary");

  const form = element("form", undefined, { class: "admin-form" });
  const heading = element("h2", "Ежедневная сводка");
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
  form.append(heading, toggle, field("Время отправки", schedule), timezone, save);
  settings.append(form);

  tabs.append(settingsTab, metricsTab);
  content.append(tabs, settings, metrics, retry);
  let current: AdminSettings | undefined;

  function selectSection(showMetrics: boolean): void {
    settings.hidden = showMetrics;
    metrics.hidden = !showMetrics;
    settingsTab.setAttribute("aria-pressed", String(!showMetrics));
    metricsTab.setAttribute("aria-pressed", String(showMetrics));
  }

  function changes(): Partial<SummarySettings> {
    const patch: Partial<SummarySettings> = {};
    if (enabled.checked !== current?.summary_enabled) patch.summary_enabled = enabled.checked;
    if (Number(schedule.value) !== current?.summary_hour) patch.summary_hour = Number(schedule.value);
    return patch;
  }

  function updateSave(): void {
    schedule.disabled = !enabled.checked;
    save.disabled = Object.keys(changes()).length === 0;
  }

  function showError(error: unknown, fallback: string): void {
    const code = error instanceof ApiError ? error.status : 0;
    status.textContent =
      code === 403 ? "Доступ есть только у администраторов Envoy." :
      code === 401 ? "Откройте админ-панель заново из чата с Envoy." :
      fallback;
    retry.hidden = code === 401 || code === 403 || current !== undefined;
    if (code === 401 || code === 403) {
      tabs.hidden = settings.hidden = metrics.hidden = true;
    }
  }

  function render(state: AdminSettings): void {
    current = state;
    enabled.checked = state.summary_enabled;
    schedule.value = String(state.summary_hour);
    timezone.textContent = `Часовой пояс сервера · ${state.summary_timezone}`;
    updateSave();
  }

  async function load(): Promise<void> {
    tabs.hidden = settings.hidden = metrics.hidden = retry.hidden = true;
    status.textContent = "Загружаем настройки…";
    try {
      const state = await api.adminSettings();
      render(state);
      metrics.replaceChildren(element("h2", "Grafana"));
      metrics.append(state.grafana_url
        ? element("a", "Открыть Grafana", {
          href: state.grafana_url, class: "admin-grafana primary", target: "_blank",
          rel: "noopener noreferrer",
        })
        : element("p", "Ссылка на Grafana пока не настроена.", { class: "muted" }));
      tabs.hidden = false;
      selectSection(false);
      status.textContent = "";
    } catch (error) {
      showError(error, "Не удалось загрузить настройки. Попробуйте ещё раз.");
    }
  }

  settingsTab.onclick = () => selectSection(false);
  metricsTab.onclick = () => selectSection(true);
  retry.onclick = load;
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
      showError(error, "Не удалось сохранить изменения. Попробуйте ещё раз.");
    } finally {
      enabled.disabled = false;
      updateSave();
    }
  };
  await load();
}
