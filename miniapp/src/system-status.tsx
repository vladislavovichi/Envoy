import { useEffect, useRef, useState } from "react";
import { dateLocale, t } from "./locale";
import type { Availability, ContainerStatus, SystemIncident, SystemStatus } from "./api";
import type { AdminActions } from "./admin";
import { isAccessLost } from "./messages";
import { Button, Disclosure, Icon } from "./ui";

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

function StatusRow({ name, caption, state, health }: {
  name: string; caption: string; state: Indicator; health?: Indicator | undefined;
}) {
  const [label, tone] = health ?? state;
  const badge = <span className="system-indicator" data-tone={tone}>{label}</span>;
  return <li>
    <div className="system-identity"><strong>{name}</strong><small>{caption}</small></div>
    {health ? <div className="system-container-indicators">
      <span data-tone={state[1] === "good" ? "quiet" : state[1]}>{state[0]}</span>{badge}
    </div> : badge}
  </li>;
}

function Incident({ value }: { value: SystemIncident }) {
  const diagnosis = value.diagnosis;
  return <Disclosure title={<span>{t(value.active ? "system.current_incident" : "system.last_incident")}</span>}>
    <div className="system-incident">
      <p className="muted">{t("system.incident_started", { date: TIME.format(new Date(value.started_at)) })}</p>
      <ul>{value.events.map(({ service, check }, index) => <li key={index}>{service} · {CHECKS[check] ?? check}</li>)}</ul>
      {diagnosis ? <>
        <h3>{t("system.diagnosis")}</h3><p>{diagnosis.summary}</p>
        <h4>{t("system.cause")}</h4><p>{diagnosis.likely_cause}</p>
        <h4>{t("system.checks")}</h4><ol>{diagnosis.next_steps.map((step, index) => <li key={index}>{step}</li>)}</ol>
      </> : <p role="status">{value.active ? DIAGNOSIS_STATE[value.state] : t("system.incident_closed")}</p>}
    </div>
  </Disclosure>;
}

function containerRows(state: SystemStatus["containers"]) {
  const kubernetes = state.source === "kubernetes";
  if (state.state !== "available") return [];
  return state.items.map(container => {
    const running = container.state === "running" && !container.completed;
    const lifecycle: Indicator = container.completed ? [t("system.completed"), "good"] : CONTAINER_STATE[container.state];
    const health = running ? container.health : null;
    const indicator = kubernetes && health ? KUBERNETES_HEALTH[health] : lifecycle;
    const dockerHealth = !kubernetes && health ? DOCKER_HEALTH[health] : undefined;
    return { container, indicator, dockerHealth, running };
  });
}

function Containers({ state, rows }: { state: SystemStatus["containers"]; rows: ReturnType<typeof containerRows> }) {
  const kubernetes = state.source === "kubernetes";
  const attention = rows.filter(({ indicator, dockerHealth }) => (dockerHealth ?? indicator)[1] !== "good").length;
  const count = state.state !== "available" ? t("system.no_data")
    : attention ? t("system.container_attention", { attention, count: rows.length }) : String(rows.length);
  const caption = state.state !== "available" ? t(state.state === "disabled" ? "system.collection_disabled" : "system.stale_snapshot")
    : rows.length ? t("system.container_updated", { date: TIME.format(new Date(state.checked_at)) }) : t("system.no_containers");
  return <Disclosure className="system-containers" title={<>
    <span>{t(kubernetes ? "system.kubernetes" : "system.docker")}</span>
    <span className="system-container-count" data-tone={attention ? "warn" : "quiet"}>{count}</span>
  </>}>
    <p className="system-docker-stamp">{caption}</p>
    <ul className="system-list">{rows.map(({ container, indicator, dockerHealth, running }) =>
      <StatusRow key={container.name} name={container.service} state={indicator}
        caption={container.reason ? `${container.name} · ${CHECKS[container.reason] ?? container.reason}` : container.name}
        health={dockerHealth ?? (!kubernetes && running ? MISSING_HEALTH : undefined)} />)}</ul>
  </Disclosure>;
}

const REFRESH_INTERVAL = 15_000;

export function SystemStatusPanel({ api, accessLost, active }: AdminActions & { active: boolean }) {
  const [status, setStatus] = useState<SystemStatus>();
  const [expanded, setExpanded] = useState(true);
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState("");
  const loadedAt = useRef(0);
  const lock = useRef(false);
  const rows = status ? containerRows(status.containers) : [];
  const alert = status && (status.incident?.active || Object.values(status.services).includes("down") ||
    rows.some(({ indicator, dockerHealth }) => indicator[1] === "bad" || dockerHealth?.[1] === "bad"));
  const stamp = status ? `${t(alert ? "system.attention" : "system.updated")} · ${TIME.format(new Date(status.checked_at))}`
    : t(message ? "system.no_data" : "system.loading");

  async function load(interactive = true) {
    if (lock.current) return;
    lock.current = true;
    setLoading(true);
    setMessage(loadedAt.current && interactive ? t("system.refreshing") : "");
    try {
      setStatus(await api.systemStatus());
      loadedAt.current = Date.now();
      setMessage("");
    } catch (error) {
      if (isAccessLost(error)) accessLost();
      else setMessage(t(loadedAt.current ? "system.refresh_error" : "system.load_error"));
    } finally { lock.current = false; setLoading(false); }
  }
  const reload = useRef(load);
  reload.current = load;
  useEffect(() => {
    if (!active) return;
    const refresh = () => { if (!document.hidden && Date.now() - loadedAt.current >= REFRESH_INTERVAL) void reload.current(false); };
    refresh();
    const timer = setInterval(refresh, REFRESH_INTERVAL);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [active, api]);

  return <section className="system-status" aria-labelledby="system-title">
    <div className="system-header">
      <div className="system-heading"><h2 id="system-title">{t("system.title")}</h2>
        <p role="status" data-tone={status ? alert ? "warn" : "quiet" : undefined}>{stamp}</p>
        {status?.server_version && <p>{t("system.server_version", { version: status.server_version })}</p>}
      </div>
      <Button className="text-button system-refresh" title={t("system.refresh")} aria-label={t("system.refresh")}
        disabled={loading} onClick={() => void load()}><Icon name="refresh" size={20} /></Button>
      <Button className="text-button system-toggle" aria-controls="system-body" aria-expanded={expanded}
        aria-label={t(expanded ? "system.collapse" : "system.expand")} onClick={() => setExpanded(value => !value)}>
        <Icon name="chevron" size={20} /></Button>
    </div>
    <p className="system-message notice" role="status">{message}</p>
    <div id="system-body" hidden={!expanded}>
      <ul className="system-list">{SERVICES.map(([id, name, caption]) => {
        const value = status?.services[id];
        return value && <StatusRow key={id} {...{ name, caption }} state={AVAILABILITY[value]} />;
      })}</ul>
      {status?.incident && <Incident value={status.incident} />}
      {status && <Containers state={status.containers} rows={rows} />}
    </div>
  </section>;
}
