import { ApiError, type AccessRole, type ApiClient, type DirectoryUser } from "./api";
import { button, disclosure, element } from "./dom";

function identity(user: DirectoryUser): HTMLElement {
  const block = element("span", undefined, { class: "access-person" });
  const title = user.name || (user.username ? `@${user.username}` : "Пользователь Telegram");
  const handle = user.name && user.username ? `@${user.username} · ` : "";
  block.append(element("bdi", title), element("small", `${handle}ID ${user.user_id}`, { class: "muted" }));
  return block;
}

export function adminAccess(api: ApiClient, accessLost: () => void): HTMLDetailsElement {
  const section = disclosure("Управление доступом");
  const content = element("div", undefined, { class: "disclosure-content" });
  const feedback = element("p", undefined, { class: "feedback", role: "status" });
  const grant = button("Выдать доступ", "primary");
  const revoke = button("Отозвать доступ");
  const actions = element("div", undefined, { class: "actions" });
  const reset = button("Сбросить приглашения");
  const picker = element("select", undefined, { id: "access-role", "aria-label": "Уровень доступа" });
  picker.append(element("option", "Пользователь", { value: "user" }),
    element("option", "Администратор", { value: "admin" }));
  const description = element("p", undefined, { class: "muted" });
  let role: AccessRole = "user";
  function selectRole(): void {
    role = picker.value === "admin" ? "admin" : "user";
    feedback.textContent = "";
    description.textContent = role === "user"
      ? "Пользователь сможет планировать встречи и подключить календарь без подписки."
      : "Администратор сможет выдавать и отзывать доступ, менять настройки бота и смотреть метрики.";
  }
  picker.onchange = selectRole;
  selectRole();
  actions.append(grant, revoke);
  content.append(element("label", "Уровень доступа", { for: "access-role" }), picker, description, actions, feedback, reset);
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
    const back = button("Назад");
    const submit = button(enable ? "Выдать доступ" : "Отозвать доступ", enable ? "primary" : "secondary error");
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
        feedback.textContent = `${enable ? "Доступ выдан" : "Доступ отозван"} · ID ${user.user_id}`;
      } catch (failure) {
        if (!lost(failure)) error.textContent = "Не удалось изменить права. Вернитесь к списку и проверьте доступ.";
      } finally {
        busy = back.disabled = submit.disabled = false;
      }
    };
    if (role === "user") {
      show(enable ? "Выдать доступ к Envoy?" : "Отозвать обычный доступ?", identity(user),
        element("p", enable ? "Пользователь сможет пользоваться приложением без подписки."
          : "Действующая подписка и права администратора сохранятся, если они есть."), error, controls);
      return;
    }
    const effect = enable
      ? "Пользователь сможет менять настройки бота, открывать метрики и управлять правами других администраторов."
      : "Пользователь потеряет права администратора. Сохранится доступ по подписке или ранее выданный обычный доступ.";
    show(enable ? "Назначить администратором?" : "Отозвать права администратора?",
      identity(user), element("p", effect), error, controls);
  }

  function invite(username: string): void {
    const back = button("Назад");
    back.onclick = () => choose(true, "@" + username);
    const create = button("Создать приглашение", "primary");
    const error = element("p", undefined, { class: "feedback error", role: "alert" });
    const controls = element("div", undefined, { class: "actions dialog-actions" });
    controls.append(back, create);
    show(`Пригласить @${username}?`,
      element("p", role === "user" ? "Получатель сможет пользоваться Envoy без подписки. Права администратора не выдаются." : "После активации приглашения пользователь сможет менять настройки бота и управлять правами других администраторов."),
      error, controls);
    create.onclick = async () => {
      busy = back.disabled = create.disabled = true;
      error.textContent = "";
      try {
        const { command } = await api.invite(username, role);
        const field = element("textarea", undefined, { readonly: "", rows: "3", "aria-label": "Команда для активации" });
        field.value = command;
        field.onclick = () => field.select();
        const close = button("Закрыть");
        close.onclick = () => dialog.close();
        const copy = button("Скопировать", "primary");
        const status = element("p", undefined, { role: "status", class: "muted" });
        copy.onclick = async () => {
          try {
            await navigator.clipboard.writeText(command);
            status.textContent = "Команда скопирована.";
          } catch {
            field.focus();
            field.select();
            status.textContent = "Скопируйте выделенную команду вручную.";
          }
        };
        controls.replaceChildren(close, copy);
        show(`${role === "user" ? "Пользователь" : "Администратор"} · @${username}`,
          element("p", `Отправьте команду лично @${username}. Права появятся, когда получатель отправит её в чат с Envoy. Код одноразовый и действует 24 часа.`),
          field, status, controls);
      } catch (failure) {
        if (!lost(failure)) error.textContent = "Не удалось создать приглашение. Попробуйте ещё раз.";
      } finally {
        busy = back.disabled = create.disabled = false;
      }
    };
  }

  function choose(enable: boolean, query = ""): void {
    feedback.textContent = "";
    const search = element("input", undefined, {
      type: "search", placeholder: "Имя, @username или ID", "aria-label": "Поиск пользователей",
      maxlength: "160", autocomplete: "off",
    });
    search.value = query;
    const list = element("div", undefined, { class: "access-list" });
    const message = element("p", undefined, { class: "muted", role: "status" });
    const inviteUser = button("", "primary access-invite");
    inviteUser.hidden = true;
    const more = button("Показать ещё", "text-button");
    const close = button("Закрыть");
    const controls = element("div", undefined, { class: "actions dialog-actions" });
    controls.append(close);
    close.onclick = () => dialog.close();
    let after = 0;
    let exactUsername = false;

    async function load(): Promise<void> {
      const current = ++revision;
      more.hidden = true;
      message.textContent = "Загружаем…";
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
          inviteUser.textContent = `Пригласить @${username}`;
          inviteUser.onclick = () => invite(username);
        }
        more.hidden = !page.more;
        more.textContent = "Показать ещё";
        message.textContent = list.childElementCount ? "" : search.value.trim()
          ? !inviteUser.hidden ? "В списке нет такого пользователя. Можно отправить адресное приглашение."
            : "Никого не нашли. Проверьте имя или Telegram ID."
          : enable ? "Введите @username, чтобы создать приглашение."
            : role === "user" ? "Нет пользователей с выданным обычным доступом." : "Нет администраторов, у которых можно отозвать права.";
      } catch (error) {
        if (current !== revision || !dialog.open || lost(error)) return;
        message.textContent = "Не удалось загрузить список.";
        more.textContent = "Повторить";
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
      message.textContent = "Ищем…";
      timer = setTimeout(() => void load(), 250);
    };
    const hint = enable ? "Выберите пользователя или введите его @username для приглашения." : "Если имя изменилось, найдите человека по Telegram ID. Владельцы и ваш аккаунт скрыты.";
    show(`${enable ? "Выдать доступ" : "Отозвать доступ"} · ${role === "user" ? "Пользователь" : "Администратор"}`,
      element("p", hint, { class: "muted" }), search, list, message, more, inviteUser, controls);
    void load();
  }

  reset.onclick = () => {
    feedback.textContent = "";
    const cancel = button("Отмена");
    const submit = button("Аннулировать все", "secondary error");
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
        feedback.textContent = "Неиспользованные приглашения аннулированы.";
      } catch (failure) {
        if (!lost(failure)) error.textContent = "Не удалось сбросить приглашения. Попробуйте ещё раз.";
      } finally {
        busy = cancel.disabled = submit.disabled = false;
      }
    };
    show("Сбросить приглашения?",
      element("p", "Все неиспользованные приглашения от всех администраторов перестанут работать. Действующие администраторы сохранят права."),
      error, controls);
  };

  grant.onclick = () => choose(true);
  revoke.onclick = () => choose(false);
  return section;
}
