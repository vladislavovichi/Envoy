import { t } from "./locale";
import { ApiError, type AccessRole, type ApiClient, type DirectoryUser } from "./api";
import { button, disclosure, element } from "./dom";

function identity(user: DirectoryUser): HTMLElement {
  const block = element("span", undefined, { class: "access-person" });
  const title = user.name || (user.username ? `@${user.username}` : t("common.telegram_user"));
  const handle = user.name && user.username ? `@${user.username} · ` : "";
  block.append(element("bdi", title), element("small", `${handle}ID ${user.user_id}`, { class: "muted" }));
  return block;
}

export function adminAccess(api: ApiClient, accessLost: () => void): HTMLDetailsElement {
  const section = disclosure(t("access.heading"));
  const content = element("div", undefined, { class: "disclosure-content" });
  const feedback = element("p", undefined, { class: "feedback", role: "status" });
  const grant = button(t("access.grant"), "primary");
  const revoke = button(t("access.revoke"));
  const actions = element("div", undefined, { class: "actions" });
  const reset = button(t("access.reset"));
  const picker = element("select", undefined, { id: "access-role", "aria-label": t("access.role") });
  picker.append(element("option", t("access.member"), { value: "user" }),
    element("option", t("access.admin"), { value: "admin" }));
  const description = element("p", undefined, { class: "muted" });
  let role: AccessRole = "user";
  function selectRole(): void {
    role = picker.value === "admin" ? "admin" : "user";
    feedback.textContent = "";
    description.textContent = role === "user"
      ? t("access.member_description")
      : t("access.admin_description");
  }
  picker.onchange = selectRole;
  selectRole();
  actions.append(grant, revoke);
  content.append(element("label", t("access.role"), { for: "access-role" }), picker, description, actions, feedback, reset);
  const dialog = element("dialog", undefined, { class: "confirmation" });
  const box = element("div", undefined, { class: "dialog-content" });
  dialog.append(box);
  section.append(content, dialog);

  let revision = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let busy = false;

  function invalidate(): void {
    revision++;
    clearTimeout(timer);
  }
  dialog.oncancel = event => { if (busy) event.preventDefault(); };
  dialog.onclose = () => {
    // A previous close event can arrive after the next picker has opened.
    if (!dialog.open) invalidate();
  };

  function lost(error: unknown): boolean {
    if (!(error instanceof ApiError) || ![401, 403].includes(error.status)) return false;
    dialog.close();
    accessLost();
    return true;
  }

  function show(title: string, ...children: Node[]): void {
    invalidate();
    dialog.setAttribute("aria-label", title);
    const heading = element("h2", title, { tabindex: "-1" });
    box.replaceChildren(heading, ...children);
    box.scrollTop = 0;
    if (!dialog.open) dialog.showModal();
    heading.focus();
  }

  function confirm(user: DirectoryUser, enable: boolean, query: string): void {
    const back = button(t("common.back"));
    const submit = button(enable ? t("access.grant") : t("access.revoke"), enable ? "primary" : "secondary error");
    const controls = element("div", undefined, { class: "actions dialog-actions" });
    const error = element("p", undefined, { class: "feedback error", role: "alert" });
    controls.append(back, submit);
    back.onclick = () => choose(enable, query);
    submit.onclick = async () => {
      busy = back.disabled = submit.disabled = true;
      error.textContent = "";
      try {
        await api.setAccess(user.user_id, enable, role);
        dialog.close();
        feedback.textContent = `${enable ? t("access.granted") : t("access.revoked")} · ID ${user.user_id}`;
      } catch (failure) {
        if (!lost(failure)) error.textContent = t("access.change_error");
      } finally {
        busy = back.disabled = submit.disabled = false;
      }
    };
    if (role === "user") {
      show(enable ? t("access.grant_member_title") : t("access.revoke_member_title"), identity(user),
        element("p", enable ? t("access.grant_member_body")
          : t("access.revoke_member_body")), error, controls);
      return;
    }
    const effect = enable
      ? t("access.grant_admin_body")
      : t("access.revoke_admin_body");
    show(enable ? t("access.grant_admin_title") : t("access.revoke_admin_title"),
      identity(user), element("p", effect), error, controls);
  }

  function invite(username: string): void {
    const back = button(t("common.back"));
    back.onclick = () => choose(true, "@" + username);
    const create = button(t("access.create_invite"), "primary");
    const error = element("p", undefined, { class: "feedback error", role: "alert" });
    const controls = element("div", undefined, { class: "actions dialog-actions" });
    controls.append(back, create);
    show(t("access.invite_title", { username }),
      element("p", role === "user" ? t("access.invite_member_body") : t("access.invite_admin_body")),
      error, controls);
    create.onclick = async () => {
      busy = back.disabled = create.disabled = true;
      error.textContent = "";
      try {
        const { command } = await api.invite(username, role);
        const field = element("textarea", undefined, { readonly: "", rows: "3", "aria-label": t("access.activation_command") });
        field.value = command;
        field.onclick = () => field.select();
        const close = button(t("common.close"));
        close.onclick = () => dialog.close();
        const copy = button(t("access.copy"), "primary");
        const status = element("p", undefined, { role: "status", class: "muted" });
        copy.onclick = async () => {
          try {
            await navigator.clipboard.writeText(command);
            status.textContent = t("access.copied");
          } catch {
            field.focus();
            field.select();
            status.textContent = t("access.copy_manually");
          }
        };
        controls.replaceChildren(close, copy);
        show(`${role === "user" ? t("access.member") : t("access.admin")} · @${username}`,
          element("p", t("access.send_invite", { username })),
          field, status, controls);
      } catch (failure) {
        if (!lost(failure)) error.textContent = t("access.invite_error");
      } finally {
        busy = back.disabled = create.disabled = false;
      }
    };
  }

  function choose(enable: boolean, query = ""): void {
    feedback.textContent = "";
    const search = element("input", undefined, {
      type: "search", placeholder: t("access.search_hint"), "aria-label": t("access.search"),
      maxlength: "160", autocomplete: "off",
    });
    search.value = query;
    const list = element("div", undefined, { class: "access-list" });
    const message = element("p", undefined, { class: "muted", role: "status" });
    const inviteUser = button("", "primary access-invite");
    inviteUser.hidden = true;
    const more = button(t("access.more"), "text-button");
    const close = button(t("common.close"));
    const controls = element("div", undefined, { class: "actions dialog-actions" });
    controls.append(close);
    close.onclick = () => dialog.close();
    let after = 0;
    let exactUsername = false;

    async function load(): Promise<void> {
      const current = ++revision;
      more.hidden = true;
      message.textContent = t("access.loading");
      try {
        const page = await api.adminUsers(!enable, search.value.trim(), after, role);
        if (!dialog.open || current !== revision) return;
        for (const user of page.users) {
          const row = button("", "access-row");
          row.append(identity(user));
          row.onclick = () => confirm(user, enable, search.value);
          list.append(row);
          after = user.user_id;
        }
        const username = search.value.trim().replace(/^@/, "");
        exactUsername ||= page.users.some(user => user.username?.toLowerCase() === username.toLowerCase());
        inviteUser.hidden = true;
        if (enable && !exactUsername && /^[a-zA-Z][a-zA-Z0-9_]{0,31}$/.test(username)) {
          inviteUser.hidden = false;
          inviteUser.textContent = t("access.invite_user", { username });
          inviteUser.onclick = () => invite(username);
        }
        more.hidden = !page.more;
        more.textContent = t("access.more");
        message.textContent = list.childElementCount ? "" : search.value.trim()
          ? !inviteUser.hidden ? t("access.user_missing")
            : t("access.no_results")
          : enable ? t("access.invite_hint")
            : role === "user" ? t("access.no_members") : t("access.no_admins");
      } catch (error) {
        if (current !== revision || !dialog.open || lost(error)) return;
        message.textContent = t("access.load_error");
        more.textContent = t("common.retry");
        more.hidden = false;
      }
    }
    more.onclick = () => void load();
    search.oninput = () => {
      invalidate();
      list.replaceChildren();
      inviteUser.hidden = true;
      after = 0;
      exactUsername = false;
      more.hidden = true;
      message.textContent = t("access.searching");
      timer = setTimeout(() => void load(), 250);
    };
    const hint = enable ? t("access.grant_hint") : t("access.revoke_hint");
    show(`${enable ? t("access.grant") : t("access.revoke")} · ${role === "user" ? t("access.member") : t("access.admin")}`,
      element("p", hint, { class: "muted" }), search, list, message, more, inviteUser, controls);
    void load();
  }

  reset.onclick = () => {
    feedback.textContent = "";
    const cancel = button(t("common.cancel"));
    const submit = button(t("access.reset_confirm"), "secondary error");
    const controls = element("div", undefined, { class: "actions dialog-actions" });
    const error = element("p", undefined, { class: "feedback error", role: "alert" });
    controls.append(cancel, submit);
    cancel.onclick = () => dialog.close();
    submit.onclick = async () => {
      busy = cancel.disabled = submit.disabled = true;
      error.textContent = "";
      try {
        await api.resetInvites();
        dialog.close();
        feedback.textContent = t("access.reset_done");
      } catch (failure) {
        if (!lost(failure)) error.textContent = t("access.reset_error");
      } finally {
        busy = cancel.disabled = submit.disabled = false;
      }
    };
    show(t("access.reset_title"),
      element("p", t("access.reset_body")),
      error, controls);
  };

  grant.onclick = () => choose(true);
  revoke.onclick = () => choose(false);
  return section;
}
