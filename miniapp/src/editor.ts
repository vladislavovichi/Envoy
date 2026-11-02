import { DEPOSIT_WARNING, formBounds, type MeetingState } from "./mandate";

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

function section(title: string): HTMLElement {
  const node = element("section", undefined, { class: "section" });
  node.append(element("h2", title));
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
): { node: HTMLDivElement; values: () => string[] } {
  const isTime = kind === "time";
  const label = isTime ? "Вариант времени" : "Место";
  const node = element("div", undefined, { class: `ordered-fields ordered-${kind}` });
  const list = element("ol");
  const add = button(isTime ? "Добавить время" : "Добавить место", "text-button add");
  const entries: { node: HTMLElement; input: HTMLInputElement; time?: HTMLInputElement }[] = [];

  function render(): void {
    list.replaceChildren(...entries.map((entry, index) => {
      const { input, time } = entry;
      const row = element("li");
      const rank = element("label", String(index + 1), { for: input.id, class: "rank" });
      input.setAttribute("aria-label", `${isTime ? "Дата варианта" : label} ${index + 1}`);
      time?.setAttribute("aria-label", `Время варианта ${index + 1}`);
      const actions = element("div", undefined, { class: "row-actions" });
      const move = (offset: number, title: string, symbol: string): HTMLButtonElement => {
        const action = button(symbol, "icon-button move-button");
        action.setAttribute("aria-label", `${title} ${label.toLowerCase()} ${index + 1}`);
        action.disabled = entries[index + offset] === undefined;
        action.onclick = () => {
          entries.splice(index, 1);
          entries.splice(index + offset, 0, entry);
          render();
          const replacement = entry.node.closest("li")?.querySelectorAll("button")[offset < 0 ? 0 : 1];
          (replacement && !replacement.disabled ? replacement : input).focus();
          onChange();
        };
        return action;
      };
      const remove = button("×", "icon-button");
      remove.setAttribute("aria-label", `Удалить ${isTime ? "вариант времени" : "место"} ${index + 1}`);
      remove.onclick = () => {
        entries.splice(index, 1);
        render();
        (entries[index]?.input ?? entries[index - 1]?.input ?? add).focus();
        onChange();
      };
      actions.append(move(-1, "Поднять", "↑"), move(1, "Опустить", "↓"), remove);
      row.append(rank, entry.node, actions);
      return row;
    }));
  }

  let sequence = 0;
  function create(value: string): HTMLInputElement {
    const input = element("input", undefined, {
      type: isTime ? "date" : "text",
      id: `${kind}-${++sequence}`,
      ...(isTime ? {} : { placeholder: "Название места" }),
    });
    if (isTime) {
      const [date = "", ...clock] = value.split("T");
      const time = element("input", undefined, {
        type: "text", placeholder: "ЧЧ:ММ", autocomplete: "off", spellcheck: "false",
      });
      input.value = date;
      time.value = clock.join("T");
      const fields = element("div", undefined, { class: "slot-fields" });
      fields.append(input, time);
      entries.push({ node: fields, input, time });
    } else {
      input.value = value;
      entries.push({ node: input, input });
    }
    return input;
  }

  for (const value of initial.length ? initial : [""]) create(value);
  add.onclick = () => {
    const input = create("");
    render();
    input.focus();
  };
  render();
  node.append(list, add);
  return {
    node,
    values: () => entries.map(({ input, time }) => {
      const value = input.value.trim();
      const clock = time?.value.trim();
      if (clock === undefined || (!value && !clock)) return value;
      return `${value}T${clock}`;
    }).filter(Boolean),
  };
}

function numberInput(id: string, value: number, min: number, max: number, step = "1"): HTMLInputElement {
  return element("input", undefined, {
    id, type: "number", min: String(min), max: String(max), step, value: String(value),
  });
}

function toggle(label: string, description: string, checked: boolean): { node: HTMLLabelElement; input: HTMLInputElement } {
  const node = element("label", undefined, { class: "toggle" });
  const copy = element("span");
  copy.append(element("strong", label), element("small", description, { class: "muted" }));
  const input = element("input", undefined, { type: "checkbox", role: "switch" });
  input.checked = checked;
  node.append(copy, input);
  return { node, input };
}

export function meetingEditor(state: MeetingState, onChange: () => void): {
  node: HTMLElement;
  current: () => MeetingState;
} {
  const node = element("div", undefined, { class: "meeting-editor" });
  const slots = orderedFields(state.slots, "time", onChange);
  const places = orderedFields(state.places, "place", onChange);
  const timeSection = section("Время");
  const placeSection = section("Места");
  const timezone = element("input", undefined, {
    id: "timezone", value: state.timezone, spellcheck: "false", autocapitalize: "none", list: "timezones",
  });
  const zones = element("datalist", undefined, { id: "timezones" });
  for (const zone of new Set([state.timezone, "UTC", ...(Intl.supportedValuesOf?.("timeZone") ?? [])])) {
    zones.append(element("option", undefined, { value: zone }));
  }
  const timeFields = element("div", undefined, { class: "entry-fields" });
  timeFields.append(slots.node, field("Часовой пояс", timezone), zones);
  timeSection.append(timeFields);
  placeSection.append(places.node);



  const rules = section("Правила встречи");
  const confirm = toggle("Подтверждать встречу вручную", "Агент спросит вас перед согласованием.", state.confirm_before_agreeing);
  const privacy = toggle("Скрывать расписание от собеседника", "Оператору Envoy расписание доступно.", state.private_calendar ?? false);
  rules.append(confirm.node, privacy.node);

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
  rules.append(preferences, depositSection);
  const priority = element("p", "Расположите время и места в порядке предпочтения.", { class: "muted priority-hint" });
  node.append(priority, timeSection, placeSection, rules);
  node.addEventListener("input", onChange);

  return {
    node,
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
