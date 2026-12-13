import { ApiError, type ApiClient, type DirectoryUser } from "./api";
import { button, disclosure, element } from "./dom";

function identity(user: DirectoryUser): HTMLElement {
  const block = element("span", undefined, { class: "access-person" });
  const title = user.name || (user.username ? `@${user.username}` : "Пользователь Telegram");
  const handle = user.name && user.username ? `@${user.username} · ` : "";
  block.append(element("bdi", title), element("small", `${handle}ID ${user.user_id}`, { class: "muted" }));
  return block;
}

export function adminAccess(api: ApiClient, accessLost: () => void): HTMLDetailsElement {
  const section = disclosure("Доступ агента");
  const content = element("div", undefined, { class: "disclosure-content" });
  const feedback = element("p", undefined, { class: "feedback", role: "status" });
  const grant = button("Выдать доступ", "primary");
  const revoke = button("Отозвать доступ");
  const actions = element("div", undefined, { class: "actions" });
  const reset = button("Сбросить приглашения");
  actions.append(grant, revoke, reset);
  content.append(element("p", "Права администратора Envoy", { class: "muted" }), actions, feedback);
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
  dialog.onclose = invalidate;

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
        await api.setAdmin(user.user_id, enable);
        dialog.close();
        feedback.textContent = `${enable ? "Доступ выдан" : "Доступ отозван"} · ID ${user.user_id}`;
      } catch (failure) {
        if (!lost(failure)) error.textContent = "Не удалось изменить права. Вернитесь к списку и проверьте доступ.";
      } finally {
        busy = back.disabled = submit.disabled = false;
      }
    };
    const effect = enable
      ? "Пользователь сможет менять настройки бота, открывать метрики и управлять правами других администраторов."
      : "Пользователь потеряет права администратора. Его личная подписка сохранится.";
    show(enable ? "Назначить администратором?" : "Отозвать права администратора?",
      identity(user), element("p", effect), error, controls);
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
    const more = button("Показать ещё", "text-button");
    const close = button("Закрыть");
    const controls = element("div", undefined, { class: "actions dialog-actions" });
    controls.append(close);
    close.onclick = () => dialog.close();
    let after = 0;

    async function load(): Promise<void> {
      const current = ++revision;
      more.hidden = true;
      message.textContent = "Загружаем…";
      try {
        const page = await api.adminUsers(!enable, search.value.trim(), after);
        if (!dialog.open || current !== revision) return;
        for (const user of page.users) {
          const row = button("", "access-row");
          row.append(identity(user));
          row.onclick = () => confirm(user, enable, search.value);
          list.append(row);
          after = user.user_id;
        }
        more.hidden = !page.more;
        more.textContent = "Показать ещё";
        message.textContent = list.childElementCount ? "" : search.value.trim()
          ? "Никого не нашли. Проверьте имя или ID."
          : enable ? "Нет доступных пользователей. Попросите человека отправить боту /start."
            : "Нет администраторов, у которых можно отозвать права.";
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
      after = 0;
      more.hidden = true;
      message.textContent = "Ищем…";
      timer = setTimeout(() => void load(), 250);
    };
    const hint = enable ? "Выберите пользователя бота." : "Владельцы и ваш аккаунт скрыты из списка.";
    show(enable ? "Кому выдать доступ?" : "У кого отозвать доступ?",
      element("p", hint, { class: "muted" }), search, list, message, more, controls);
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
      element("p", "Все неиспользованные коды admin_… от всех администраторов перестанут работать. Действующие администраторы сохранят права."),
      error, controls);
  };

  grant.onclick = () => choose(true);
  revoke.onclick = () => choose(false);
  return section;
}
