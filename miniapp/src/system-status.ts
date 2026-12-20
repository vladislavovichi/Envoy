import { dateLocale, t } from "./locale";
import { ApiClient, ApiError, type Availability, type ContainerStatus, type SystemIncident, type SystemStatus } from "./api";
import { button, disclosure, element } from "./editor";
import { icon } from "./icons";

type Indicator = readonly [label: string, tone: "good" | "warn" | "bad" | "quiet"];

const SERVICES = [
  ["telegram", t("system.telegram"), "Telegram Bot API"],
  ["postgres", "PostgreSQL", t("system.postgres")],
  ["redis", "Redis", t("system.redis")],
  ["caila", "Caila", t("system.caila")],
] as const;

const AVAILABILITY: Record<Availability, Indicator> = {
  up: [t("system.availability_up"), "good"],
  down: [t("system.availability_down"), "bad"],
  disabled: [t("system.availability_disabled"), "quiet"],
};

const CONTAINER_STATE: Record<ContainerStatus["state"], Indicator> = {
  created: [t("system.created"), "warn"],
  running: [t("system.running"), "good"],
  paused: [t("system.paused"), "warn"],
  restarting: [t("system.restarting"), "warn"],
  exited: [t("system.exited"), "bad"],
  dead: [t("system.dead"), "bad"],
  removing: [t("system.removing"), "warn"],
  unknown: [t("system.unknown"), "quiet"],
};

const DOCKER_HEALTH: Record<NonNullable<ContainerStatus["health"]>, Indicator> = {
  healthy: [t("system.healthy"), "good"],
  unhealthy: [t("system.unhealthy"), "bad"],
  starting: [t("system.awaiting_check"), "warn"],
};

const KUBERNETES_HEALTH: typeof DOCKER_HEALTH = {
  healthy: [t("system.ready"), "good"],
  unhealthy: [t("system.unhealthy"), "bad"],
  starting: [t("system.starting"), "warn"],
};

const MISSING_HEALTH: Indicator = [t("system.no_health"), "quiet"];

const CHECKS: Record<string, string> = {
  probe: t("system.check_probe"),
  container: t("system.check_container"),
  snapshot: t("system.check_snapshot"),
  crash_loop: t("system.check_crash_loop"),
  image_pull: t("system.check_image_pull"),
  out_of_memory: t("system.check_memory"),
  configuration_error: t("system.check_configuration"),
};

const DIAGNOSIS_STATE = {
  disabled: t("system.diagnosis_disabled"),
  pending: t("system.diagnosing"),
  unavailable: t("system.diagnosis_unavailable"),
  ready: "",
};

const TIME = new Intl.DateTimeFormat(dateLocale, { dateStyle: "short", timeStyle: "medium" });

function statusRow(name: string, caption: string, state: Indicator, health?: Indicator): HTMLElement {
  const identity = element("div", undefined, { class: "system-identity" });
  identity.append(element("strong", name), element("small", caption));
  const [label, tone] = health ?? state;
  const badge = element("span", label, { class: "system-indicator", "data-tone": tone });
  const row = element("li");
  row.append(identity);
  if (health) {
    const indicators = element("div", undefined, { class: "system-container-indicators" });
    indicators.append(
      element("span", state[0], { "data-tone": state[1] === "good" ? "quiet" : state[1] }),
      badge,
    );
    row.append(indicators);
  } else {
    row.append(badge);
  }
  return row;
}

export function systemStatusPanel(api: ApiClient, accessLost: () => void) {
  const panel = element("section", undefined, { class: "system-status", "aria-labelledby": "system-title" });
  const title = element("div", undefined, { class: "system-heading" });
  const stamp = element("p", t("system.loading"), { role: "status" });
  const refresh = button("", "text-button system-refresh");
  refresh.setAttribute("aria-label", t("system.refresh"));
  refresh.title = t("system.refresh");
  refresh.append(icon("refresh", 20));
  title.append(element("h2", t("system.title"), { id: "system-title" }), stamp);

  const toggle = button("", "text-button system-toggle");
  toggle.setAttribute("aria-controls", "system-body");
  toggle.append(icon("chevron", 20));
  const body = element("div", undefined, { id: "system-body" });
  function setExpanded(expanded: boolean): void {
    toggle.setAttribute("aria-expanded", String(expanded));
    toggle.setAttribute("aria-label", expanded ? t("system.collapse") : t("system.expand"));
    body.hidden = !expanded;
  }
  toggle.onclick = () => setExpanded(body.hidden === true);
  setExpanded(true);

  const header = element("div", undefined, { class: "system-header" });
  header.append(title, refresh, toggle);
  const services = element("ul", undefined, { class: "system-list" });
  const live = element("p", undefined, { class: "system-message notice", role: "status" });
  const docker = disclosure("");
  docker.classList.add("system-containers");
  const summary = docker.querySelector("summary")!;
  const count = element("span", undefined, { class: "system-container-count" });
  const runtime = element("span");
  summary.append(runtime, count);
  const dockerStamp = element("p", undefined, { class: "system-docker-stamp" });
  const containers = element("ul", undefined, { class: "system-list" });
  docker.append(dockerStamp, containers);
  docker.hidden = true;
  const incident = disclosure("");
  const incidentTitle = element("span");
  incident.querySelector("summary")!.append(incidentTitle);
  const incidentBody = element("div", undefined, { class: "system-incident" });
  incident.append(incidentBody);
  incident.hidden = true;
  body.append(services, incident, docker);
  panel.append(header, live, body);

  function renderIncident(value: SystemIncident | null | undefined): void {
    incident.hidden = !value;
    if (!value) {
      incident.open = false;
      incidentBody.replaceChildren();
      return;
    }
    incidentTitle.textContent = value.active ? t("system.current_incident") : t("system.last_incident");
    const events = element("ul");
    for (const { service, check } of value.events) {
      events.append(element("li", `${service} · ${CHECKS[check] ?? check}`));
    }
    incidentBody.replaceChildren(
      element("p", t("system.incident_started", { date: TIME.format(new Date(value.started_at)) }), { class: "muted" }),
      events,
    );
    const diagnosis = value.diagnosis;
    if (!diagnosis) {
      const message = value.active
        ? DIAGNOSIS_STATE[value.state]
        : t("system.incident_closed");
      incidentBody.append(element("p", message, { role: "status" }));
      return;
    }
    const steps = element("ol");
    for (const step of diagnosis.next_steps) steps.append(element("li", step));
    incidentBody.append(
      element("h3", t("system.diagnosis")),
      element("p", diagnosis.summary),
      element("h4", t("system.cause")),
      element("p", diagnosis.likely_cause),
      element("h4", t("system.checks")),
      steps,
    );
  }

  function render(status: SystemStatus): void {
    const state = status.containers;
    const kubernetes = state.source === "kubernetes";
    const rows = state.state === "available"
      ? state.items.map(container => {
        const running = container.state === "running" && !container.completed;
        const lifecycle: Indicator = container.completed ? [t("system.completed"), "good"] : CONTAINER_STATE[container.state];
        const health = running ? container.health : null;
        const indicator = kubernetes && health ? KUBERNETES_HEALTH[health] : lifecycle;
        const dockerHealth = !kubernetes && health ? DOCKER_HEALTH[health] : undefined;
        return { container, indicator, dockerHealth, running };
      })
      : [];
    const alert = status.incident?.active || Object.values(status.services).includes("down")
      || rows.some(({ indicator, dockerHealth }) => indicator[1] === "bad" || dockerHealth?.[1] === "bad");
    stamp.textContent = `${alert ? t("system.attention") : t("system.updated")} · ${TIME.format(new Date(status.checked_at))}`;
    stamp.dataset.tone = alert ? "warn" : "quiet";
    services.replaceChildren(...SERVICES.flatMap(([id, name, caption]) => {
      const availability = status.services[id];
      return availability ? [statusRow(name, caption, AVAILABILITY[availability])] : [];
    }));
    renderIncident(status.incident);
    docker.hidden = false;
    runtime.textContent = kubernetes ? t("system.kubernetes") : t("system.docker");
    if (state.state !== "available") {
      count.textContent = t("system.no_data");
      count.dataset.tone = "quiet";
      dockerStamp.textContent = state.state === "disabled"
        ? t("system.collection_disabled")
        : t("system.stale_snapshot");
      containers.replaceChildren();
      return;
    }
    const attention = rows.filter(({ indicator, dockerHealth }) =>
      (dockerHealth ?? indicator)[1] !== "good").length;
    count.textContent = attention ? t("system.container_attention", { attention, count: rows.length }) : String(rows.length);
    count.dataset.tone = attention ? "warn" : "quiet";
    dockerStamp.textContent = rows.length
      ? t("system.container_updated", { date: TIME.format(new Date(state.checked_at)) })
      : t("system.no_containers");
    containers.replaceChildren(...rows.map(({ container, indicator, dockerHealth, running }) => {
      const caption = container.reason
        ? `${container.name} · ${CHECKS[container.reason] ?? container.reason}`
        : container.name;
      const health = dockerHealth ?? (!kubernetes && running ? MISSING_HEALTH : undefined);
      return statusRow(container.service, caption, indicator, health);
    }));
  }

  let loadedAt = 0;
  let timer: ReturnType<typeof setTimeout>;
  function schedule(): void {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (panel.isConnected && !panel.closest("[hidden]") && !document.hidden) void load(false);
    }, 15_000);
  }
  async function load(interactive = true): Promise<void> {
    if (refresh.disabled) return;
    refresh.disabled = true;
    live.textContent = loadedAt && interactive ? t("system.refreshing") : "";
    try {
      render(await api.systemStatus());
      loadedAt = Date.now();
      live.textContent = "";
    } catch (error) {
      if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
        accessLost();
      } else {
        if (!loadedAt) stamp.textContent = t("system.no_data");
        live.textContent = loadedAt
          ? t("system.refresh_error")
          : t("system.load_error");
      }
    } finally {
      refresh.disabled = false;
      schedule();
    }
  }

  refresh.onclick = () => void load();
  return {
    panel,
    open: () => {
      if (Date.now() - loadedAt > 15_000) void load(false);
      else schedule();
    },
  };
}
