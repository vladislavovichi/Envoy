import { ApiClient, ApiError, type Availability, type ContainerStatus, type SystemStatus } from "./api";
import { button, disclosure, element } from "./editor";
import { icon } from "./icons";

type Indicator = readonly [label: string, tone: "good" | "warn" | "bad" | "quiet"];

const SERVICES = [
  ["telegram", "Бот Envoy", "Telegram Bot API"],
  ["postgres", "PostgreSQL", "Проверка запроса к базе"],
  ["redis", "Redis", "Проверка соединения"],
] as const;

const AVAILABILITY: Record<Availability, Indicator> = {
  up: ["Отвечает", "good"],
  down: ["Недоступен", "bad"],
  disabled: ["Не настроен", "quiet"],
};

const CONTAINER_STATE: Record<ContainerStatus["state"], Indicator> = {
  created: ["Создан", "warn"],
  running: ["Запущен", "good"],
  paused: ["На паузе", "warn"],
  restarting: ["Перезапуск", "warn"],
  exited: ["Остановлен", "bad"],
  dead: ["Авария", "bad"],
  removing: ["Удаляется", "warn"],
  unknown: ["Неизвестно", "quiet"],
};

const TIME = new Intl.DateTimeFormat("ru-RU", { dateStyle: "short", timeStyle: "medium" });

function containerIndicator(container: ContainerStatus): Indicator {
  if (container.completed) return ["Завершён", "good"];
  if (container.state !== "running") return CONTAINER_STATE[container.state];
  if (container.health === "unhealthy") return ["Сбой проверки", "bad"];
  if (container.health === "starting") return ["Запускается", "warn"];
  if (container.health === "healthy") return ["Готов", "good"];
  return CONTAINER_STATE.running;
}

function statusRow(name: string, caption: string, [label, tone]: Indicator): HTMLElement {
  const identity = element("div", undefined, { class: "system-identity" });
  identity.append(element("strong", name), element("small", caption));
  const row = element("li");
  row.append(identity, element("span", label, { class: "system-indicator", "data-tone": tone }));
  return row;
}

export function systemStatusPanel(api: ApiClient, accessLost: () => void) {
  const panel = element("section", undefined, { class: "system-status", "aria-labelledby": "system-title" });
  const title = element("div", undefined, { class: "system-heading" });
  const stamp = element("p", "Проверяем сервисы…", { role: "status" });
  const refresh = button("", "text-button system-refresh");
  refresh.setAttribute("aria-label", "Обновить");
  refresh.title = "Обновить";
  refresh.append(icon("refresh", 20));
  title.append(element("h2", "Состояние системы", { id: "system-title" }), stamp);

  const header = element("div", undefined, { class: "system-header" });
  header.append(title, refresh);
  const services = element("ul", undefined, { class: "system-list" });
  const live = element("p", undefined, { class: "system-message notice", role: "status" });
  const docker = disclosure("");
  const summary = docker.querySelector("summary")!;
  const count = element("span", undefined, { class: "system-container-count" });
  summary.append(element("span", "Контейнеры Docker"), count);
  const dockerStamp = element("p", undefined, { class: "system-docker-stamp" });
  const containers = element("ul", undefined, { class: "system-list" });
  docker.append(dockerStamp, containers);
  docker.hidden = true;
  panel.append(header, live, services, docker);

  function render(status: SystemStatus): void {
    stamp.textContent = `Проверено ${TIME.format(new Date(status.checked_at))}`;
    services.replaceChildren(...SERVICES.map(([id, name, caption]) =>
      statusRow(name, caption, AVAILABILITY[status.services[id]])));
    docker.hidden = false;
    const state = status.containers;
    if (state.state !== "available") {
      count.textContent = "Нет данных";
      count.dataset.tone = "quiet";
      dockerStamp.textContent = state.state === "disabled"
        ? "Сбор статусов Docker не настроен."
        : "Свежий снимок недоступен. Попробуйте обновить позже.";
      containers.replaceChildren();
      return;
    }
    const rows = state.items.map(container => ({ container, indicator: containerIndicator(container) }));
    const attention = rows.filter(({ indicator }) => indicator[1] !== "good").length;
    count.textContent = attention ? `Внимание (${attention}/${rows.length})` : String(rows.length);
    count.dataset.tone = attention ? "warn" : "quiet";
    dockerStamp.textContent = rows.length
      ? `Снимок ${TIME.format(new Date(state.checked_at))}`
      : "В проекте нет контейнеров.";
    containers.replaceChildren(...rows.map(({ container, indicator }) =>
      statusRow(container.service, container.name, indicator)));
  }

  let loaded = false;
  async function load(): Promise<void> {
    if (refresh.disabled) return;
    refresh.disabled = true;
    live.textContent = loaded ? "Обновляем состояние…" : "";
    try {
      render(await api.systemStatus());
      loaded = true;
      live.textContent = "";
    } catch (error) {
      if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
        accessLost();
      } else {
        if (!loaded) stamp.textContent = "Нет данных";
        live.textContent = loaded
          ? "Не удалось обновить. Показаны результаты предыдущей проверки."
          : "Не удалось получить состояние. Попробуйте обновить.";
      }
    } finally {
      refresh.disabled = false;
    }
  }

  refresh.onclick = () => void load();
  return { panel, open: () => { if (!loaded) void load(); } };
}
