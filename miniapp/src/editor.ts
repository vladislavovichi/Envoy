import { DEPOSIT_WARNING, formBounds, type MeetingState } from "./mandate";
import { dayChoices, slotError, splitSlot } from "./schedule";

export function element<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  text?: string,
  attributes: Record<string, string> = {},
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}

export function button(text: string, style = "secondary"): HTMLButtonElement {
  return element("button", text, { type: "button", class: style });
}

export function field(label: string, control: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, hint?: string): HTMLElement {
  const node = element("div", undefined, { class: "field" });
  node.append(element("label", label, { for: control.id }), control);
  if (hint !== undefined) {
    const id = `${control.id}-hint`;
    control.setAttribute("aria-describedby", id);
    node.append(element("p", hint, { id, class: "muted" }));
  }
  return node;
}

export function disclosure(title: string): HTMLDetailsElement {
  const node = element("details", undefined, { class: "disclosure" });
  node.append(element("summary", title));
  return node;
}

function orderedFields(
  initial: string[],
  kind: "time" | "place",
  onChange: () => void,
  timezone?: HTMLInputElement,
) {
  const isTime = kind === "time";
  const label = isTime ? "вариант времени" : "место";
  const node = element("div", undefined, { class: `ordered-fields ordered-${kind}` });
  const title = element("div", undefined, { class: "section-title" });
  const add = button("Добавить", "text-button add");
  add.setAttribute("aria-label", isTime ? "Добавить время" : "Добавить место");
  title.append(element("h2", isTime ? "Когда" : "Где"), add);
  const list = element("ol");
  const hint = element("p", "Первый вариант — самый удобный.", { class: "muted priority-hint" });
  const entries: { node: HTMLElement; input: HTMLInputElement; time?: HTMLInputElement }[] = [];
  const zoneLabel = button("", "zone-button");
  if (timezone) {
    zoneLabel.onclick = () => {
      const advanced = timezone.closest("details");
      if (advanced) advanced.open = true;
      timezone.focus();
      timezone.select();
    };
  }
  let sequence = 0;

  function render(): void {
    hint.hidden = entries.length < 2;
    list.replaceChildren(...entries.map((entry, index) => {
      const { input, time } = entry;
      const row = element("li");
      input.setAttribute("aria-label", `${isTime ? "Дата варианта" : "Место"} ${index + 1}`);
      time?.setAttribute("aria-label", `Время варианта ${index + 1}`);
      if (entries.length > 1) {
        const actions = element("div", undefined, { class: "row-actions" });
        actions.append(element("span", `Вариант ${index + 1}`, { class: "muted" }));
        const move = (offset: number, title: string, symbol: string) => {
          if (!entries[index + offset]) return;
          const action = button(symbol, "icon-button");
          action.setAttribute("aria-label", `${title} ${label} ${index + 1}`);
          action.onclick = () => {
            entries.splice(index, 1);
            entries.splice(index + offset, 0, entry);
            render();
            entry.node.closest("li")?.querySelector("button")?.focus();
            onChange();
          };
          actions.append(action);
        };
        move(-1, "Поднять", "↑");
        move(1, "Опустить", "↓");
        const remove = button("×", "icon-button");
        remove.setAttribute("aria-label", `Удалить ${label} ${index + 1}`);
        remove.onclick = () => {
          entries.splice(index, 1);
          render();
          (entries[index]?.input ?? entries[index - 1]?.input ?? add).focus();
          onChange();
        };
        actions.append(remove);
        row.append(actions);
      }
      row.append(entry.node);
      return row;
    }));
    if (timezone) {
      const quickDays = entries.length === 1 && list.querySelector(".quick-days");
      (quickDays || node).append(zoneLabel);
    }
  }

  function updateDays(): void {
    if (!timezone) return;
    const zone = timezone.value.trim();
    zoneLabel.textContent = zone === "Europe/Moscow" ? "Москва" : zone.replaceAll("_", " ") || "Часовой пояс";
    zoneLabel.setAttribute("aria-label", `Изменить часовой пояс, сейчас ${zone}`);
    let days: string[] = [];
    try {
      days = dayChoices(zone);
    } catch {
      // The zone can be incomplete while the user is editing it.
    }
    for (const { input, node } of entries) {
      input.min = days[0] ?? "";
      node.querySelectorAll<HTMLButtonElement>(".day-choice").forEach((choice, index) => {
        choice.disabled = !days[index];
        choice.setAttribute("aria-pressed", String(input.value === days[index]));
      });
    }
  }

  function create(value: string): HTMLInputElement {
    const input = element("input", undefined, {
      type: isTime ? "date" : "text",
      id: `${kind}-${++sequence}`,
    });
    if (isTime && timezone) {
      const time = element("input", undefined, {
        type: "time", id: `clock-${sequence}`, step: "60", lang: "ru",
      });
      [input.value, time.value] = splitSlot(value);
      const group = element("div", undefined, { class: "slot" });
      const fields = element("div", undefined, { class: "slot-fields" });
      fields.append(field("Дата", input), field("Время", time));
      const days = element("div", undefined, { class: "quick-days" });
      for (const [index, title] of ["Сегодня", "Завтра"].entries()) {
        const choice = button(title, "day-choice");
        choice.onclick = () => {
          input.value = dayChoices(timezone.value.trim())[index]!;
          input.dispatchEvent(new Event("input", { bubbles: true }));
          if (!time.value) {
            time.focus();
            try { time.showPicker?.(); } catch { /* The native field remains usable. */ }
          }
        };
        days.append(choice);
      }
      input.addEventListener("input", updateDays);
      group.append(fields, days);
      entries.push({ node: group, input, time });
    } else {
      input.placeholder = "Адрес, место или ссылка";
      input.value = value;
      entries.push({ node: input, input });
    }
    return input;
  }

  for (const value of initial.length ? initial : [""]) create(value);
  add.onclick = () => {
    const input = create("");
    render();
    updateDays();
    input.focus();
    onChange();
  };
  if (timezone) {
    timezone.addEventListener("input", updateDays);
    node.addEventListener("focusin", updateDays);
    window.addEventListener("focus", updateDays);
    updateDays();
  }
  node.append(title, list, hint);
  render();
  return {
    node,
    values: () => entries.map(({ input, time }) => {
      const value = input.value.trim();
      if (!time || (!value && !time.value)) return value;
      return `${value}T${time.value}`;
    }).filter(Boolean),
    check: () => {
      const seen = new Set<string>();
      for (const { input, time } of entries) {
        const value = time ? `${input.value}T${time.value}` : input.value.trim();
        const error = seen.has(value)
          ? (time ? "Это время уже добавлено." : "Это место уже добавлено.")
          : time && timezone ? slotError(value, timezone.value.trim())
          : value ? "" : "Укажите место встречи.";
        if (error) {
          const control = time && input.value && input.value >= input.min ? time : input;
          control.setAttribute("aria-invalid", "true");
          control.focus();
          throw new Error(error);
        }
        seen.add(value);
      }
    },
  };
}

function numberInput(id: string, value: number, min: number, max: number, step = "1"): HTMLInputElement {
  return element("input", undefined, {
    id, type: "number", min: String(min), max: String(max), step, value: String(value),
  });
}

function toggle(label: string, description: string, checked: boolean): { node: HTMLLabelElement; input: HTMLInputElement; hint: HTMLElement } {
  const node = element("label", undefined, { class: "toggle" });
  const copy = element("span");
  const hint = element("small", description, { class: "muted" });
  copy.append(element("strong", label), hint);
  const input = element("input", undefined, { type: "checkbox", role: "switch" });
  input.checked = checked;
  node.append(copy, input);
  return { node, input, hint };
}

export function meetingEditor(state: MeetingState, onChange: () => void): {
  node: HTMLElement;
  current: () => MeetingState;
  check: () => void;
} {
  const node = element("div", undefined, { class: "meeting-editor" });
  const timezone = element("input", undefined, {
    id: "timezone", value: state.timezone, spellcheck: "false", autocapitalize: "none", list: "timezones",
  });
  const zones = element("datalist", undefined, { id: "timezones" });
  for (const zone of new Set([state.timezone, "UTC", ...(Intl.supportedValuesOf?.("timeZone") ?? [])])) {
    zones.append(element("option", undefined, { value: zone }));
  }
  const slots = orderedFields(state.slots, "time", onChange, timezone);
  const places = orderedFields(state.places, "place", onChange);
  const rules = element("div", undefined, { class: "rules" });
  const confirm = toggle("Согласовать со мной", "", state.confirm_before_agreeing);
  const describeConfirmation = () => {
    confirm.hint.textContent = confirm.input.checked
      ? "Агент дождётся вашего решения."
      : "Агент сможет подтвердить встречу сам.";
  };
  confirm.input.addEventListener("change", describeConfirmation);
  describeConfirmation();
  const privacy = toggle("Скрыть расписание", "Оператору Envoy расписание доступно.", state.private_calendar ?? false);
  const advanced = disclosure("Дополнительно");
  const advancedContent = element("div", undefined, { class: "disclosure-content" });
  const zoneField = field("Часовой пояс", timezone);
  advancedContent.append(zoneField, zones, privacy.node);
  advanced.append(advancedContent);
  rules.append(confirm.node, advanced);

  const bounds = formBounds();
  const preferences = disclosure("Приоритеты и ограничения");
  const extra = element("div", undefined, { class: "disclosure-content" });
  const excluded = element("textarea", state.excluded.join("\n"), { id: "excluded", rows: "2" });
  const weight = element("input", undefined, {
    id: "weight", type: "range", min: "0", max: "100", value: String(state.time_weight),
  });
  const weighting = element("output", undefined, { for: "weight", class: "weighting" });
  const updateWeight = () => {
    weighting.textContent = `Время ${weight.value}% / место ${100 - weight.valueAsNumber}%`;
  };
  weight.addEventListener("input", updateWeight);
  updateWeight();
  const reservation = numberInput("reservation", state.reservation, bounds.reservation.min, bounds.reservation.max, "any");
  const rounds = numberInput("rounds", state.max_rounds, bounds.maxRounds.min, bounds.maxRounds.max);
  const limits = element("div", undefined, { class: "field-grid" });
  limits.append(
    field("Минимальная оценка", reservation, "От 0 до 1. Чем выше, тем строже отбор."),
    field("Лимит раундов", rounds, "Сколько обменов предложениями допускается."),
  );
  extra.append(
    field("Исключённые места", excluded, "Каждое место с новой строки."),
    field("Приоритет времени", weight),
    weighting,
    limits,
  );
  preferences.append(extra);

  const depositSection = disclosure("Залог");
  const deposit = numberInput("deposit", state.deposit_stars ?? 0, bounds.deposit.min, bounds.deposit.max);
  const depositContent = element("div", undefined, { class: "disclosure-content" });
  depositContent.append(field("Сумма в Stars", deposit, "Укажите 0, если залог не нужен."), element("p", DEPOSIT_WARNING, { class: "notice" }));
  depositSection.append(depositContent);
  advancedContent.append(preferences, depositSection);
  node.append(slots.node, places.node, rules);
  node.addEventListener("input", () => {
    node.querySelectorAll("[aria-invalid]").forEach(input => input.removeAttribute("aria-invalid"));
    onChange();
  });

  return {
    node,
    check: () => {
      try {
        dayChoices(timezone.value.trim());
      } catch {
        advanced.open = true;
        timezone.focus();
        throw new Error("Выберите часовой пояс из списка.");
      }
      slots.check();
      places.check();
      for (const input of [reservation, rounds, deposit]) {
        if (input.value && input.validity.valid) continue;
        advanced.open = true;
        (input === deposit ? depositSection : preferences).open = true;
        input.setAttribute("aria-invalid", "true");
        input.focus();
        throw new Error(`Укажите число от ${input.min} до ${input.max}.`);
      }
    },
    current: () => ({
      slots: slots.values(),
      timezone: timezone.value.trim(),
      places: places.values(),
      excluded: excluded.value.split("\n").map((line) => line.trim()).filter(Boolean),
      time_weight: weight.valueAsNumber,
      reservation: reservation.valueAsNumber,
      max_rounds: rounds.valueAsNumber,
      confirm_before_agreeing: confirm.input.checked,
      private_calendar: privacy.input.checked,
      deposit_stars: deposit.valueAsNumber,
    }),
  };
}
