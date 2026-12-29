import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { t } from "./locale";
import type { AccessRole, ApiClient, DirectoryUser } from "./api";
import type { AdminActions } from "./admin";
import { isAccessLost } from "./messages";
import { Button, Disclosure, Icon, Modal } from "./ui";

function Identity({ user }: { user: DirectoryUser }) {
  const title = user.name || (user.username ? `@${user.username}` : t("common.telegram_user"));
  const handle = user.name && user.username ? `@${user.username} · ` : "";
  return <span className="access-person"><bdi>{title}</bdi><small className="muted">{handle}ID {user.user_id}</small></span>;
}

type AccessDialog =
  | { kind: "search"; enable: boolean; query: string }
  | { kind: "confirm"; enable: boolean; query: string; user: DirectoryUser }
  | { kind: "invite"; username: string }
  | { kind: "command"; username: string; command: string }
  | { kind: "reset" };

export function AdminAccess({ api, accessLost }: AdminActions) {
  const [role, setRole] = useState<AccessRole>("user");
  const [dialog, setDialog] = useState<AccessDialog>();
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const commandField = useRef<HTMLTextAreaElement>(null);
  const member = role === "user";
  const roleLabel = t(member ? "access.member" : "access.admin");
  const enable = dialog && "enable" in dialog ? dialog.enable : true;
  const action = t(enable ? "access.grant" : "access.revoke");
  const title = dialog?.kind === "search" ? `${action} · ${roleLabel}`
    : dialog?.kind === "confirm" ? t(member
      ? enable ? "access.grant_member_title" : "access.revoke_member_title"
      : enable ? "access.grant_admin_title" : "access.revoke_admin_title")
    : dialog?.kind === "invite" ? t("access.invite_title", { username: dialog.username })
    : dialog?.kind === "command" ? `${roleLabel} · @${dialog.username}`
    : dialog?.kind === "reset" ? t("access.reset_title") : "";

  useLayoutEffect(() => {
    if (!dialog) return;
    if (box.current) box.current.scrollTop = 0;
    heading.current?.focus();
  }, [dialog]);

  function show(next: AccessDialog) {
    setFeedback("");
    setError("");
    setCopied("");
    setDialog(next);
  }
  function choose(enable: boolean, query = "") { show({ kind: "search", enable, query }); }
  function close() { setDialog(undefined); }
  function lost(failure: unknown) {
    if (!isAccessLost(failure)) return false;
    close();
    accessLost();
    return true;
  }
  async function submit(run: () => Promise<void>, failure: string) {
    setBusy(true);
    setError("");
    try { await run(); }
    catch (error) { if (!lost(error)) setError(failure); }
    finally { setBusy(false); }
  }

  return <Disclosure title={<><Icon name="shield" />{t("access.heading")}</>}>
    <div className="disclosure-content">
      <label htmlFor="access-role">{t("access.role")}</label>
      <select id="access-role" aria-label={t("access.role")} value={role} onChange={event => {
        setRole(event.currentTarget.value === "admin" ? "admin" : "user");
        setFeedback("");
      }}>
        <option value="user">{t("access.member")}</option><option value="admin">{t("access.admin")}</option>
      </select>
      <p className="muted">{t(member ? "access.member_description" : "access.admin_description")}</p>
      <div className="actions">
        <Button className="primary" onClick={() => choose(true)}>{t("access.grant")}</Button>
        <Button onClick={() => choose(false)}>{t("access.revoke")}</Button>
      </div>
      <p className="feedback" role="status">{feedback}</p>
      <Button onClick={() => show({ kind: "reset" })}>{t("access.reset")}</Button>
    </div>
    <Modal open={Boolean(dialog)} busy={busy} onClose={close} className="confirmation" aria-label={title}>
      {dialog && <div className="dialog-content" ref={box}>
        <h2 tabIndex={-1} ref={heading}>{title}</h2>
        {dialog.kind === "search" && <Directory api={api} role={role} enable={dialog.enable} initialQuery={dialog.query}
          onLost={lost} onSelect={(user, query) => show({ kind: "confirm", enable, user, query })}
          onInvite={username => show({ kind: "invite", username })} close={close} />}
        {dialog.kind === "confirm" && <>
          <Identity user={dialog.user} />
          <p>{t(member
            ? enable ? "access.grant_member_body" : "access.revoke_member_body"
            : enable ? "access.grant_admin_body" : "access.revoke_admin_body")}</p>
          <p className="feedback error" role="alert">{error}</p>
          <div className="actions dialog-actions">
            <Button disabled={busy} onClick={() => choose(enable, dialog.query)}>{t("common.back")}</Button>
            <Button disabled={busy} className={enable ? "primary" : "secondary error"} onClick={() => void submit(async () => {
              await api.setAccess(dialog.user.user_id, enable, role);
              close();
              setFeedback(`${t(enable ? "access.granted" : "access.revoked")} · ID ${dialog.user.user_id}`);
            }, t("access.change_error"))}>{action}</Button>
          </div>
        </>}
        {dialog.kind === "invite" && <>
          <p>{t(member ? "access.invite_member_body" : "access.invite_admin_body")}</p>
          <p className="feedback error" role="alert">{error}</p>
          <div className="actions dialog-actions">
            <Button disabled={busy} onClick={() => choose(true, "@" + dialog.username)}>{t("common.back")}</Button>
            <Button disabled={busy} className="primary" onClick={() => void submit(async () => {
              const { command } = await api.invite(dialog.username, role);
              show({ kind: "command", username: dialog.username, command });
            }, t("access.invite_error"))}>{t("access.create_invite")}</Button>
          </div>
        </>}
        {dialog.kind === "command" && <>
          <p>{t("access.send_invite", { username: dialog.username })}</p>
          <textarea ref={commandField} rows={3} readOnly aria-label={t("access.activation_command")} value={dialog.command}
            onClick={event => event.currentTarget.select()} />
          <p role="status" className="muted">{copied}</p>
          <div className="actions dialog-actions">
            <Button onClick={close}>{t("common.close")}</Button>
            <Button className="primary" onClick={async () => {
              try {
                await navigator.clipboard.writeText(dialog.command);
                setCopied(t("access.copied"));
              } catch {
                commandField.current?.focus();
                commandField.current?.select();
                setCopied(t("access.copy_manually"));
              }
            }}>{t("access.copy")}</Button>
          </div>
        </>}
        {dialog.kind === "reset" && <>
          <p>{t("access.reset_body")}</p>
          <p className="feedback error" role="alert">{error}</p>
          <div className="actions dialog-actions">
            <Button disabled={busy} onClick={close}>{t("common.cancel")}</Button>
            <Button disabled={busy} className="secondary error" onClick={() => void submit(async () => {
              await api.resetInvites();
              close();
              setFeedback(t("access.reset_done"));
            }, t("access.reset_error"))}>{t("access.reset_confirm")}</Button>
          </div>
        </>}
      </div>}
    </Modal>
  </Disclosure>;
}

function Directory({ api, role, enable, initialQuery, onLost, onSelect, onInvite, close }: {
  api: ApiClient; role: AccessRole; enable: boolean; initialQuery: string;
  onLost: (failure: unknown) => boolean; onSelect: (user: DirectoryUser, query: string) => void;
  onInvite: (username: string) => void; close: () => void;
}) {
  const [query, setQuery] = useState(initialQuery);
  const [users, setUsers] = useState<DirectoryUser[]>([]);
  const [more, setMore] = useState(false);
  const [phase, setPhase] = useState<"searching" | "loading" | "error" | "ready">("loading");
  const revision = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const username = query.trim().replace(/^@/, "");
  const invite = enable && phase === "ready" && /^[a-zA-Z][a-zA-Z0-9_]{0,31}$/.test(username)
    && !users.some(user => user.username?.toLowerCase() === username.toLowerCase());

  async function load(search: string, previous: DirectoryUser[] = []) {
    const current = ++revision.current;
    setPhase("loading");
    setMore(false);
    try {
      const result = await api.adminUsers(!enable, search.trim(), previous.at(-1)?.user_id ?? 0, role);
      if (current !== revision.current) return;
      setUsers([...previous, ...result.users]);
      setMore(result.more);
      setPhase("ready");
    } catch (error) {
      if (current === revision.current && !onLost(error)) setPhase("error");
    }
  }
  useEffect(() => {
    void load(initialQuery);
    return () => { revision.current++; clearTimeout(timer.current); };
  }, []);
  const message = phase === "searching" ? t("access.searching") : phase === "loading" ? t("access.loading")
    : phase === "error" ? t("access.load_error") : users.length ? "" : query.trim()
      ? t(invite ? "access.user_missing" : "access.no_results") : t(enable ? "access.invite_hint" : role === "user" ? "access.no_members" : "access.no_admins");

  return <>
    <p className="muted">{t(enable ? "access.grant_hint" : "access.revoke_hint")}</p>
    <input type="search" placeholder={t("access.search_hint")} aria-label={t("access.search")} maxLength={160} autoComplete="off"
      value={query} onChange={event => {
        const value = event.currentTarget.value;
        revision.current++;
        clearTimeout(timer.current);
        setQuery(value);
        setUsers([]);
        setMore(false);
        setPhase("searching");
        timer.current = setTimeout(() => void load(value), 250);
      }} />
    <div className="access-list">{users.map(user => <Button key={user.user_id} className="access-row" onClick={() => onSelect(user, query)}>
      <Identity user={user} />
    </Button>)}</div>
    <p className="muted" role="status">{message}</p>
    <Button className="text-button" hidden={!more && phase !== "error"} onClick={() => void load(query, users)}>
      {t(phase === "error" ? "common.retry" : "access.more")}
    </Button>
    <Button className="primary access-invite" hidden={!invite} onClick={() => onInvite(username)}>{t("access.invite_user", { username })}</Button>
    <div className="actions dialog-actions"><Button onClick={close}>{t("common.close")}</Button></div>
  </>;
}
