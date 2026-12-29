import { Fragment, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, type ActiveStatus, type ApiClient, type CalendarStatus, type MeetingPreferences } from "./api";
import { MiniApp, SIGNING_UNAVAILABLE, type PendingConfirmation } from "./app";
import { CalendarFreePeriods, CalendarSync } from "./calendar";
import { createRecovery, type OwnerKey } from "./crypto";
import type { DraftStore } from "./draft";
import { MeetingEditor, type EditorHandle } from "./editor";
import { dateLocale, t } from "./locale";
import { buildMandate, readMeetingMandate, type MeetingState } from "./mandate";
import { explain, formatDate } from "./messages";
import { dayChoices, isPastWeekSlot, minuteLabel, weekdayLabel, weekStart } from "./schedule";
import { Button, Disclosure, Modal } from "./ui";

function needsStatusRefresh(error: unknown): boolean {
  return error instanceof ApiError && ["stale_version", "signing_required", "stale_key"].includes(error.reason);
}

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

function workHours({ weekdays, start_minute, end_minute }: NonNullable<MeetingState["calendar_schedule"]>): string {
  return `${weekdays.map(weekdayLabel).join(", ")} · ${minuteLabel(start_minute)}–${minuteLabel(end_minute)}`;
}

function Review({ state }: { state: MeetingState }) {
  const rows: [string, string[]][] = [
    [t("app.review_when"), state.calendar_schedule ? [t("calendar.source"), workHours(state.calendar_schedule)] : state.slots.map(slot => {
      const [start, end] = slot.split("/");
      return end ? `${formatDate(`${start}Z`, DATE)} — ${end.includes("T") ? formatDate(`${end}Z`, DATE) : end}`
        : formatDate(`${start}Z`, DATE);
    })],
    [t("common.timezone"), [state.timezone]],
    [t("common.where"), state.places],
    [t("app.validity"), [t(state.keep_across_weeks || state.calendar_schedule ? "app.until_replaced" : "app.until_monday")]],
  ];
  if (state.excluded.length) rows.push([t("common.excluded_places"), state.excluded]);
  rows.push(
    [t("app.confirmation"), [t(state.confirm_before_agreeing ? "app.manual" : "app.auto")]],
    [t("app.schedule"), [t(state.private_calendar ? "app.hidden_schedule" : "app.visible_schedule")]],
  );
  if (state.deposit_stars) rows.push([t("common.deposit"), [`${state.deposit_stars} Stars`]]);
  return <div>
    <dl className="review">{rows.map(([label, values]) => <Fragment key={label}>
      <dt>{label}</dt><dd>{values.length === 1 ? values[0] : <ol>{values.map((value, index) => <li key={index}>{value}</li>)}</ol>}</dd>
    </Fragment>)}</dl>
    <Disclosure title={t("app.negotiation_parameters")} open={state.time_weight !== DEFAULTS.time_weight ||
      state.reservation !== DEFAULTS.reservation || state.max_rounds !== DEFAULTS.max_rounds}>
      <p>{t("app.weighting", { time: state.time_weight, place: 100 - state.time_weight })}</p>
      <p>{t("app.limits", { score: state.reservation, rounds: state.max_rounds })}</p>
    </Disclosure>
  </div>;
}

function ActiveChoices({ mandate, calendar }: {
  mandate: NonNullable<ActiveStatus["mandate"]>; calendar: CalendarStatus;
}) {
  const issues = mandate.body.issues;
  if (!Array.isArray(issues)) return null;
  const state = readMeetingMandate(mandate.body, DEFAULTS.timezone);
  const groups = [["time", t("app.review_when")], ["place", t("common.where")]].flatMap(([id, label]) => {
    if (id === "time" && state?.calendar_schedule) {
      return [<div key={id}><strong>{t("calendar.source")}</strong>
        <p>{workHours(state.calendar_schedule)}</p>
        <CalendarFreePeriods {...{ calendar }} schedule={state.calendar_schedule} zone={state.timezone} />
      </div>];
    }
    const issue = issues.find((entry: unknown) =>
      entry && typeof entry === "object" && "id" in entry && entry.id === id && "choices" in entry);
    if (!Array.isArray(issue?.choices)) return [];
    const values = issue.choices.flatMap((choice: unknown, index: number) => {
      if (typeof choice !== "string") return [];
      if (id !== "time") return [choice];
      const end: unknown = Array.isArray(issue.ends) ? issue.ends[index] : undefined;
      const start = formatDate(choice, LOCAL_DATE);
      return [typeof end === "string" ? `${start} — ${formatDate(end, LOCAL_DATE)}` : start];
    });
    return values.length ? [<div key={id}><strong>{label}</strong>
      <ul>{values.map((value: string, index: number) => <li key={index}>{value}</li>)}</ul></div>] : [];
  });
  return groups.length ? <div className="active-choices">{groups}</div> : null;
}

function statusText(status: ActiveStatus): string {
  if (!status.mandate) return t("app.no_terms");
  const signer = t(status.mandate.attestation === "owner" ? "app.signed_by_you" : "app.signed_by_envoy");
  return t("app.version", { version: status.mandate.version, signer });
}

type LoadedEditor = {
  status: ActiveStatus; preferences: MeetingPreferences; state: MeetingState; draftProblem: string;
};

export function Terms({ api, ownerKey, drafts, draftStorageAvailable, active, focusHeading }: {
  api: ApiClient; ownerKey: OwnerKey; drafts: DraftStore; draftStorageAvailable: boolean; active: boolean; focusHeading: boolean;
}) {
  const [app] = useState(() => new MiniApp(api, ownerKey, drafts));
  const [loaded, setLoaded] = useState<LoadedEditor>();
  const [loadError, setLoadError] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  async function load() {
    setLoadError("");
    try {
      const [status, preferences] = await Promise.all([app.init(), api.meetingPreferences()]);
      const saved = readMeetingMandate(status.mandate?.body, DEFAULTS.timezone);
      const previous = readMeetingMandate(status.previous_schedule ?? undefined, DEFAULTS.timezone);
      let state = { ...DEFAULTS, timezone: previous?.timezone ?? DEFAULTS.timezone };
      let draftProblem = "";
      if (!saved) {
        try { state = await app.loadDraft(state); }
        catch { draftProblem = t("app.draft_error"); }
      }
      setLoaded({ status, preferences, state, draftProblem });
    } catch (error) {
      setLoadError(explain(error));
    }
  }
  useEffect(() => { void load(); }, [app, api]);
  useLayoutEffect(() => {
    if (active && focusHeading) heading.current?.focus({ preventScroll: true });
  }, [active, focusHeading, loaded]);

  const header = <header className="page-header"><h1 ref={heading} tabIndex={-1}>{t("app.editor_title")}</h1></header>;
  return <div className="app-screen" hidden={!active}>
    {loaded ? <LoadedTerms {...{ api, ownerKey, app, loaded, draftStorageAvailable, active, header }} />
      : <div className="content">{header}<p role="status" className="notice">{loadError || t("app.loading_terms")}</p>
        {loadError && <Button onClick={() => void load()}>{t("app.retry_load")}</Button>}</div>}
  </div>;
}

type Confirmation = { id: number; title: string; body: ReactNode; label: string; run: () => Promise<void> };

function LoadedTerms({ api, ownerKey, app, loaded, draftStorageAvailable, active, header }: {
  api: ApiClient; ownerKey: OwnerKey; app: MiniApp; loaded: LoadedEditor; draftStorageAvailable: boolean; active: boolean; header: ReactNode;
}) {
  const [status, setStatus] = useState(loaded.status);
  const [source, setSource] = useState(loaded.status);
  const [preferences, setPreferences] = useState(loaded.preferences);
  const [calendarMode, setCalendarMode] = useState(false);
  const [calendar, setCalendar] = useState<CalendarStatus>({ connected: false });
  const [feedback, setFeedback] = useState({ text: loaded.draftProblem, error: Boolean(loaded.draftProblem) });
  const [preferenceFeedback, setPreferenceFeedback] = useState({ text: "", error: false });
  const [syncing, setSyncing] = useState(false);
  const syncLock = useRef(false);
  const [stale, setStale] = useState(false);
  const [operations, setOperations] = useState<string[]>([]);
  const [dialog, setDialog] = useState<Confirmation>();
  const [dialogBusy, setDialogBusy] = useState(false);
  const [dialogError, setDialogError] = useState("");
  const dialogSequence = useRef(0);
  const dialogHeading = useRef<HTMLHeadingElement>(null);
  const dialogBox = useRef<HTMLDivElement>(null);
  const dialogNext = useRef<HTMLButtonElement>(null);
  const recoveryInput = useRef<HTMLInputElement>(null);
  const editor = useRef<EditorHandle>(null);
  const security = useRef<HTMLDetailsElement>(null);
  const edits = useRef(0);
  const feedbackRevision = useRef(0);
  const shown = useRef(false);
  const { mandate, delegation: access } = status;
  const saved = readMeetingMandate(source.mandate?.body, DEFAULTS.timezone);
  const previous = readMeetingMandate(source.previous_schedule ?? undefined, DEFAULTS.timezone);
  const canSign = app.mode === "sign";
  const valid = access && access.mandate_id === mandate?.id && access.version === mandate?.version
    && Date.parse(access.expires_at) > Date.now();
  const meeting = mandate?.attestation === "platform" ? readMeetingMandate(mandate.body, DEFAULTS.timezone) : null;
  const hasPastWeek = meeting?.slots.some(value => isPastWeekSlot(value, weekStart(dayChoices(meeting.timezone)[0])));
  const zone = typeof mandate?.body.meeting_timezone === "string" ? mandate.body.meeting_timezone : undefined;

  function announce(text: string, error = false) {
    feedbackRevision.current++;
    setFeedback({ text, error });
  }
  function markStale(message: string) {
    setStale(true);
    announce(message, true);
  }
  function renderStatus(next: ActiveStatus) {
    setStale(false);
    setStatus(next);
  }
  function closeDialog() { setDialog(undefined); }
  function showDialog(title: string, body: ReactNode, label: string, run: () => Promise<void>) {
    setDialogError("");
    setDialog({ id: ++dialogSequence.current, title, body, label, run });
  }
  useLayoutEffect(() => {
    if (!dialog) return;
    if (dialogBox.current) dialogBox.current.scrollTop = 0;
    dialogHeading.current?.focus({ preventScroll: true });
  }, [dialog]);

  async function runDialog() {
    if (!dialog || dialogBusy) return;
    setDialogBusy(true);
    setDialogError("");
    try { await dialog.run(); }
    catch (error) {
      if (needsStatusRefresh(error)) {
        closeDialog();
        markStale(explain(error));
      } else {
        setDialogError(explain(error));
        requestAnimationFrame(() => dialogNext.current?.focus());
      }
    } finally { setDialogBusy(false); }
  }

  function confirm(pending: PendingConfirmation, action: string, success: string, extra?: ReactNode, after?: () => Promise<void>) {
    showDialog(pending.title, <>{pending.details.map((line, index) => <p key={index}>{line}</p>)}{extra}</>, action, async () => {
      const outcome = await app.approve(pending);
      if (!outcome.active) {
        closeDialog();
        markStale(t(outcome.status === "confirmed" ? "app.signed_refresh" : "app.signature_uncertain"));
        return;
      }
      renderStatus(outcome.active);
      if (outcome.status === "unknown") {
        closeDialog();
        announce(t("app.signature_review"), true);
      } else if (after) await after();
      else {
        closeDialog();
        announce(success);
      }
    });
  }

  async function operation(name: string, run: () => Promise<void>) {
    if (operations.includes(name)) return;
    setOperations(current => [...current, name]);
    try { await run(); }
    catch (error) {
      if (needsStatusRefresh(error)) markStale(explain(error));
      else announce(explain(error), true);
    } finally { setOperations(current => current.filter(value => value !== name)); }
  }
  async function withKey(next: () => Promise<void>) {
    if (app.status?.enrolled) {
      if (!(await ownerKey.exists())) throw new Error(t("app.owner_key_required"));
      await next();
      return;
    }
    confirm(await app.prepareEnroll(), t("app.confirm_key"), "", <p>{t("app.key_hint")}</p>, next);
  }

  async function syncPreferences(changes?: Partial<MeetingPreferences>) {
    if (syncLock.current || (!changes && mandate?.body.template === "meeting")) return;
    syncLock.current = true;
    setSyncing(true);
    setPreferenceFeedback({ text: changes ? t("common.settings_saving") : "", error: false });
    const requested = (state: MeetingPreferences) => changes
      ? Object.fromEntries(Object.keys(changes).map(key => [key, state[key as keyof MeetingPreferences]]))
      : state;
    try {
      const next = await (changes ? api.updateMeetingPreferences(changes) : api.meetingPreferences());
      setPreferences(next);
      editor.current?.setPreferences(requested(next));
      setPreferenceFeedback({ text: changes ? t("common.settings_saved") : "", error: false });
    } catch (error) {
      if (changes) editor.current?.setPreferences(requested(preferences));
      setPreferenceFeedback({ text: t(changes ? "app.preferences_uncertain" : "app.preferences_error", { error: explain(error) }), error: true });
    } finally {
      syncLock.current = false;
      setSyncing(false);
    }
  }
  const sync = useRef(syncPreferences);
  sync.current = syncPreferences;
  useEffect(() => {
    if (!active) return;
    if (shown.current) void sync.current();
    shown.current = true;
    const visible = () => { if (!document.hidden) void sync.current(); };
    document.addEventListener("visibilitychange", visible);
    return () => document.removeEventListener("visibilitychange", visible);
  }, [active]);

  async function refresh() {
    const next = await app.init();
    if (next.mandate?.id !== mandate?.id) setSource(next);
    renderStatus(next);
    announce(t("app.refreshed"));
  }

  async function setupCode() {
    if (!(await ownerKey.exists())) throw new Error(t("app.create_code_device"));
    const backup = await createRecovery();
    showDialog(t("app.save_code_title"), <>
      <p>{t("app.save_code_body")}</p><code className="recovery-code" dir="ltr">{backup.code}</code>
      <p className="muted">{t("app.save_code_confirm")}</p>
    </>, t("app.code_saved"), async () => {
      const challenge = await api.challenge("set_recovery", { public_key: backup.publicKey });
      await api.confirm(challenge.id, await ownerKey.signChallenge(challenge));
      closeDialog();
      renderStatus(await app.init());
      announce(t("app.code_active"));
    });
  }

  function recoverOwner(recoveryKey: string) {
    showDialog(t("app.revoke_owner_title"), <><p>{t("app.revoke_owner_body")}</p>
      <input ref={recoveryInput} type="password" autoComplete="off" autoCapitalize="none" spellCheck={false}
        placeholder={t("common.recovery_code")} aria-label={t("common.recovery_code")} />
    </>, t("app.revoke_and_replace"), async () => {
      const input = recoveryInput.current!;
      const replacement = await ownerKey.stageRecovery(input.value, recoveryKey);
      input.value = "";
      const challenge = await api.challenge("recover_owner", { public_key: replacement.publicKey });
      try { await api.confirm(challenge.id, await replacement.sign(challenge.bytes_to_sign)); }
      catch (error) {
        if (error instanceof ApiError) throw error;
        closeDialog();
        markStale(t("app.revoke_uncertain"));
        return;
      }
      closeDialog();
      renderStatus(await app.init());
      announce(t("app.owner_revoked"));
      if (security.current) security.current.open = true;
    });
  }

  async function saveDraft() {
    const draft = editor.current!.current(true);
    if (![draft.reservation, draft.max_rounds, draft.deposit_stars].every(Number.isFinite)) {
      throw new Error(t("app.numeric_fields"));
    }
    const edit = edits.current;
    const notice = feedbackRevision.current;
    await app.saveDraft(draft);
    if (notice === feedbackRevision.current && edit === edits.current &&
      JSON.stringify(editor.current?.current(true)) === JSON.stringify(draft)) announce(t("app.draft_saved"));
  }

  async function publish() {
    if (syncLock.current) throw new Error(t("app.wait_preferences"));
    editor.current!.check();
    const draft = editor.current!.current();
    let current = mandate;
    let required = status.mandate_key_required;
    if (current?.expires_at && Date.parse(current.expires_at) <= Date.now()) {
      const updated = await app.init();
      if (updated.mandate?.id !== current.id && updated.mandate) throw new ApiError(409, "stale_version");
      renderStatus(updated);
      current = updated.mandate;
      required = updated.mandate_key_required;
    }
    const body = buildMandate(draft, current?.body, DEFAULTS.timezone);
    if (!required) {
      showDialog(t("app.review_title"), <Review state={draft} />, t("app.publish_without_key"), async () => {
        try {
          await api.publishMandate(body, current?.id ?? null);
        } catch (error) {
          if (error instanceof ApiError && error.status < 500) throw error;
          closeDialog();
          markStale(t("app.publish_uncertain"));
          return;
        }
        closeDialog();
        try {
          renderStatus(await app.init());
          announce(t("app.published"));
        } catch {
          markStale(t("app.published_refresh"));
        }
      });
      return;
    }
    const signDraft = async () => {
      confirm(await app.preparePublish(draft, current, DEFAULTS.timezone), t("app.publish"), t("app.published"), <Review state={draft} />);
    };
    if (app.status?.enrolled) await withKey(signDraft);
    else showDialog(t("app.review_title"), <Review state={draft} />, t("app.create_key_continue"), () => withKey(signDraft));
  }

  async function changeMandatePolicy(required: boolean) {
    await withKey(async () => {
      confirm(await app.prepareMandatePolicy(required),
        t(required ? "app.enable_mandate_key" : "app.disable_mandate_key"),
        t(required ? "app.mandate_key_enabled" : "app.mandate_key_disabled"));
    });
  }

  function action(key: string, label: string, run: () => Promise<void>, className?: string) {
    return <Button className={className} disabled={operations.includes(key) || (key === "publish" && stale)}
      onClick={() => void operation(key, run)}>{label}</Button>;
  }

  return <>
    <div className="content terms-panel">
      {header}
      <CalendarSync api={api} onChange={setCalendar}
        autoRefresh={active && (calendarMode || Boolean(mandate?.body.calendar_schedule))} />
      <MeetingEditor key={source.mandate?.id ?? "draft"} ref={editor} initial={saved ?? { ...loaded.state, ...preferences }}
        {...{ saved, preferences, calendar }} previousSlots={previous?.slots ?? []} disabled={syncing}
        onChange={() => { edits.current++; if (feedback.text) announce(""); }}
        onCalendarModeChange={setCalendarMode}
        onPreferenceChange={changes => void syncPreferences(changes)}>
        <p className={`feedback${preferenceFeedback.error ? " error" : ""}`} role="status">{preferenceFeedback.text}</p>
      </MeetingEditor>
      <div className="active-status" hidden={!stale && Boolean(mandate)}>
        <p>{stale ? t("app.refresh") : statusText(status)}</p>
        {stale && action("refresh", t("app.refresh_status"), refresh, "text-button")}
      </div>
      {mandate && <Disclosure className="active-details" title={t("app.active_terms")} hidden={stale}>
        <p className="muted">{statusText(status)}</p>
        {mandate.expires_at && <p className="muted">{t("app.expiry", {
          date: formatDate(mandate.expires_at, new Intl.DateTimeFormat(dateLocale, { dateStyle: "long", timeStyle: "short", timeZone: zone })),
        })}</p>}
        <ActiveChoices {...{ mandate, calendar }} />
        {canSign && action("cancel", t("app.cancel_terms"), () => withKey(async () => {
          confirm(await app.prepareCancel(mandate), t("app.cancel_terms"), t("app.terms_cancelled"), <ActiveChoices {...{ mandate, calendar }} />);
        }), "text-button error")}
      </Disclosure>}
      <label className="toggle mandate-key-toggle">
        <strong>{t("app.mandate_key_policy")}</strong>
        <input type="checkbox" checked={status.mandate_key_required}
          disabled={!canSign || stale || operations.includes("mandate-policy")}
          onChange={event => {
            const required = event.currentTarget.checked;
            void operation("mandate-policy", () => changeMandatePolicy(required));
          }} />
      </label>
      <Disclosure ref={security} title={t("common.owner_key")} hidden={!status.enrolled || !canSign}>
        <div className="disclosure-content">{status.recovery_key ? <>
          <p className="muted">{t("app.recovery_active")}</p>
          <Button className="secondary error" onClick={() => recoverOwner(status.recovery_key!)}>{t("app.revoke_with_code")}</Button>
        </> : <><p>{t("app.recovery_hint")}</p>{action("code", t("app.create_code"), setupCode)}</>}</div>
      </Disclosure>
      <Disclosure title={t("app.agent_negotiation")} hidden={!mandate && !access}>
        <div className="disclosure-content">{stale ? <p className="muted">{t("app.refresh_access")}</p> : <>
          <p className="muted">{valid ? t("app.agent_access", { version: access.version, date: formatDate(access.expires_at, DAY) })
            : t(access ? "app.agent_access_expired" : "app.agent_access_missing")}</p>
          {canSign && mandate?.attestation === "platform" && !hasPastWeek && action("copy", t("app.sign_current"), () => withKey(async () => {
            confirm(await app.prepareCopy(), t("app.publish"), t("app.published_signed"), <ActiveChoices {...{ mandate, calendar }} />);
          }))}
          {canSign && mandate?.attestation === "owner" && !valid && action("grant", t("app.allow_agent"), () => withKey(async () => {
            confirm(await app.prepare("delegate"), t("app.sign_access"), t("app.access_granted"),
              <p>{t("app.agent_version", { version: mandate.version })}</p>);
          }))}
          {canSign && access && action("revoke", t("app.revoke_access"), () => withKey(async () => {
            confirm(await app.prepare("revoke_key"), t("app.confirm_revoke"), t("app.access_revoked"), <p>{t("app.revoked_agent_hint")}</p>);
          }))}
          {canSign && !mandate && <p className="muted">{t("app.sign_terms_first")}</p>}
        </>}</div>
      </Disclosure>
      {!canSign && <p className="notice">{SIGNING_UNAVAILABLE}</p>}
      {!draftStorageAvailable && <p className="notice">{t("app.no_draft_storage")}</p>}
    </div>
    <footer className="action-bar terms-panel"><div className="action-content">
      <p className={`feedback${feedback.error ? " error" : ""}`} role="status">{feedback.text}</p>
      <div className="actions">
        {draftStorageAvailable && action("save", t("app.save_draft"), saveDraft, "text-button")}
        {(canSign || !status.mandate_key_required) && action("publish", t("app.review_terms"), publish, "primary")}
      </div>
    </div></footer>
    <Modal open={Boolean(dialog)} busy={dialogBusy} onClose={closeDialog} className="confirmation" aria-labelledby="dialog-title">
      {dialog && <div className="dialog-content" ref={dialogBox} key={dialog.id}>
        <h2 id="dialog-title" tabIndex={-1} ref={dialogHeading}>{dialog.title}</h2>
        {dialog.body}
        <p className="feedback error" role="alert">{dialogError}</p>
        <div className="actions dialog-actions">
          <Button disabled={dialogBusy} onClick={closeDialog}>{t("common.back")}</Button>
          <Button ref={dialogNext} className="primary" disabled={dialogBusy} onClick={() => void runDialog()}>
            {dialogBusy ? t("app.wait") : dialog.label}
          </Button>
        </div>
      </div>}
    </Modal>
  </>;
}
