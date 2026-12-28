import { useEffect, useRef, useState, type FormEvent } from "react";
import { dateLocale, t } from "./locale";
import { type ApiClient, type AdminSettings, type SummarySettings } from "./api";
import type { DraftStore } from "./draft";
import type { TelegramStore } from "./storage";
import { isAccessLost } from "./messages";
import { webApp } from "./telegram";
import { AdminAccess } from "./admin-access";
import { SystemStatusPanel } from "./system-status";
import { Button, Disclosure, Field, Icon, Modal } from "./ui";

export type AdminActions = { api: ApiClient; accessLost: () => void };

// Leave time for the browser to redeem Envoy's 60-second ticket.
const GRAFANA_LINK_MAX_AGE_MS = 50_000;

function openGrafana(url: string): void {
  const app = webApp();
  if (app?.openLink) app.openLink(url, { try_browser: "chrome" });
  else window.open(url, "_blank", "noopener,noreferrer");
}

type DeviceResetProps = { secure: TelegramStore; device: TelegramStore; drafts: DraftStore };

export function Admin({ api, accessLost, active, secure, device, drafts }: AdminActions & DeviceResetProps & { active: boolean }) {
  const [settings, setSettings] = useState<AdminSettings>();
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  async function load() {
    if (loading || settings) return;
    setLoading(true);
    setFailed(false);
    try { setSettings(await api.adminSettings()); }
    catch (error) {
      if (isAccessLost(error)) accessLost();
      else setFailed(true);
    } finally { setLoading(false); }
  }
  const reload = useRef(load);
  reload.current = load;
  useEffect(() => {
    if (!active) return;
    void reload.current();
    const visible = () => { if (!document.hidden) void reload.current(); };
    document.addEventListener("visibilitychange", visible);
    return () => document.removeEventListener("visibilitychange", visible);
  }, [active]);

  return <section className="content admin-panel" hidden={!active}>
    <h1 className="page-header">{t("app.admin_panel")}</h1>
    <div className="admin-layout">
      <SystemStatusPanel {...{ api, active, accessLost }} />
      <div className="admin-controls">
        <AdminAccess {...{ api, accessLost }} />
        {settings ? <>
          <Disclosure title={<><Icon name="tune" />{t("admin.settings")}</>}>
            <SummaryForm {...{ api, accessLost }} initial={settings} />
            {settings.caila && <CailaModelForm {...{ api, accessLost }} initial={settings.caila} />}
          </Disclosure>
          <Metrics {...{ api, accessLost }} settings={settings} />
        </> : <div className="admin-configuration" hidden={!loading && !failed}>
          <p className="notice" role="status">{t(failed ? "admin.settings_error" : "admin.loading")}</p>
          <Button hidden={!failed} onClick={() => void load()}>{t("common.retry")}</Button>
        </div>}
        <DeviceReset {...{ secure, device, drafts }} />
      </div>
    </div>
  </section>;
}

function SummaryForm({ api, initial, accessLost }: AdminActions & { initial: AdminSettings }) {
  const [current, setCurrent] = useState(initial);
  const [enabled, setEnabled] = useState(initial.summary_enabled);
  const [hour, setHour] = useState(initial.summary_hour);
  const [status, setStatus] = useState("");
  const [saving, setSaving] = useState(false);
  const changed = enabled !== current.summary_enabled || hour !== current.summary_hour;
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (saving || !changed) return;
    const patch: Partial<SummarySettings> = {};
    if (enabled !== current.summary_enabled) patch.summary_enabled = enabled;
    if (hour !== current.summary_hour) patch.summary_hour = hour;
    setSaving(true);
    setStatus(t("common.settings_saving"));
    try {
      const updated = await api.updateAdminSettings(patch);
      setCurrent(updated);
      setEnabled(updated.summary_enabled);
      setHour(updated.summary_hour);
      setStatus(t("common.settings_saved"));
    } catch (error) {
      if (isAccessLost(error)) accessLost();
      else setStatus(t("admin.save_error"));
    } finally { setSaving(false); }
  }

  return <form className="admin-form" onSubmit={submit}>
    <h2>{t("admin.summary")}</h2>
    <label className="admin-toggle">
      <input id="summary-enabled" type="checkbox" checked={enabled} disabled={saving}
        onChange={event => { setEnabled(event.currentTarget.checked); setStatus(""); }} />{t("admin.enable_summary")}
    </label>
    <Field id="summary-hour" label={t("admin.time")}>
      <select id="summary-hour" value={hour} disabled={!enabled || saving}
        onChange={event => { setHour(Number(event.currentTarget.value)); setStatus(""); }}>
        {Array.from({ length: 24 }, (_, value) => <option key={value} value={value}>{String(value).padStart(2, "0")}:00</option>)}
      </select>
    </Field>
    <p className="muted">{t("admin.server_timezone", { summary_timezone: current.summary_timezone })}</p>
    <Button className="primary" type="submit" disabled={saving || !changed}>{t("admin.save")}</Button>
    <p className="notice" role="status">{status}</p>
  </form>;
}

function CailaModelForm({ api, initial, accessLost }: AdminActions & { initial: NonNullable<AdminSettings["caila"]> }) {
  const [current, setCurrent] = useState(initial.model);
  const [model, setModel] = useState(initial.model);
  const [status, setStatus] = useState("");
  const [saving, setSaving] = useState(false);
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (saving || model === current) return;
    setSaving(true);
    setStatus(t("admin.saving_model"));
    try {
      const result = await api.updateCailaModel(model);
      setCurrent(result.model);
      setModel(result.model);
      setStatus(t("admin.model_saved"));
    } catch (error) {
      if (isAccessLost(error)) accessLost();
      else setStatus(t("admin.model_error"));
    } finally { setSaving(false); }
  }
  return <form className="admin-form" onSubmit={submit}>
    <Field id="caila-model" label={t("admin.model")}>
      <select id="caila-model" value={model} disabled={saving || initial.available.length < 2}
        onChange={event => { setModel(event.currentTarget.value); setStatus(""); }}>
        {initial.available.map(value => <option key={value} value={value}>{value}</option>)}
      </select>
    </Field>
    <Button className="primary" type="submit" disabled={saving || model === current}>{t("admin.save_model")}</Button>
    <p className="notice" role="status">{status}</p>
  </form>;
}

function Metrics({ api, settings, accessLost }: AdminActions & { settings: AdminSettings }) {
  const [status, setStatus] = useState("");
  const [loading, setLoading] = useState(false);
  const login = useRef<{ url: string; validUntil: number }>(undefined);
  const { grafana_url: url, grafana_auth_proxy: proxy } = settings;
  async function prepare(promptToOpen = false) {
    if (loading || (login.current && Date.now() < login.current.validUntil)) return;
    const validUntil = Date.now() + GRAFANA_LINK_MAX_AGE_MS;
    login.current = undefined;
    setLoading(true);
    setStatus(t("admin.grafana_loading"));
    try {
      login.current = { url: (await api.grafanaLogin()).url, validUntil };
      setStatus(promptToOpen ? t("admin.grafana_ready") : "");
    } catch (error) {
      if (isAccessLost(error)) accessLost();
      else setStatus(t("admin.grafana_error"));
    } finally { setLoading(false); }
  }
  return <Disclosure title={<><Icon name="activity" />{t("admin.metrics")}</>} onToggle={event => {
    if (event.currentTarget.open && proxy && url) void prepare();
  }}>
    {url && proxy ? <>
      <Button className="admin-grafana primary" disabled={loading} onClick={() => {
        if (!login.current || Date.now() >= login.current.validUntil) { void prepare(true); return; }
        const ticket = login.current.url;
        login.current = undefined;
        setStatus("");
        try { openGrafana(ticket); } catch { setStatus(t("admin.grafana_error")); }
      }}>{t("admin.grafana")}</Button>
      <p className="notice" role="status">{status}</p>
    </> : url ? <a href={url} className="admin-grafana primary" target="_blank" rel="noopener noreferrer"
      onClick={event => {
        if (!webApp()?.openLink) return;
        event.preventDefault();
        openGrafana(event.currentTarget.href);
      }}>{t("admin.grafana")}</a> : <p className="muted">{t("admin.grafana_missing")}</p>}
  </Disclosure>;
}

function DeviceReset({ secure, device, drafts }: DeviceResetProps) {
  const [open, setOpen] = useState(false);
  const [started, setStarted] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [remaining, setRemaining] = useState([
    { store: secure, label: t("admin.deleted_keys") },
    { store: device, label: t("admin.deleted_drafts") },
  ]);
  const back = useRef<HTMLButtonElement>(null);

  async function clear() {
    setStarted(true);
    setBusy(true);
    setMessage(t("admin.deleting"));
    await drafts.waitForWrites();
    const results = await Promise.allSettled(remaining.map(({ store }) => store.clear()));
    const failed = remaining.filter((_, index) => results[index]?.status === "rejected");
    setRemaining(failed);
    setMessage(failed.length ? t("admin.remove_error", { items: new Intl.ListFormat(dateLocale).format(failed.map(({ label }) => label)) })
      : t("admin.removed"));
    setBusy(false);
    requestAnimationFrame(() => back.current?.focus());
  }

  return <Disclosure title={<><Icon name="device" />{t("admin.device_storage")}</>}>
    <div className="disclosure-content"><Button className="secondary error" onClick={() => setOpen(true)}>
      {t("admin.remove_device_data")}
    </Button></div>
    <Modal open={open} busy={started} focus="[data-reset-back]" onClose={() => setOpen(false)}
      className="confirmation device-confirmation" aria-labelledby="device-reset-title">
      <div className="dialog-content">
        <h2 id="device-reset-title">{t("admin.reset_title")}</h2>
        <p>{t("admin.reset_body")}</p>
        <p className={`feedback${started && !busy && remaining.length ? " error" : ""}`} role="status">{message}</p>
        <div className="actions dialog-actions">
          <Button ref={back} data-reset-back disabled={busy} onClick={() => { if (started) location.reload(); else setOpen(false); }}>
            {t(started ? "admin.reopen_app" : "common.cancel")}
          </Button>
          <Button className="secondary error" hidden={!remaining.length} disabled={busy} onClick={() => void clear()}>
            {t(started && !busy ? "admin.retry_remove" : "admin.delete")}
          </Button>
        </div>
      </div>
    </Modal>
  </Disclosure>;
}
