import { button, disclosure, element, field } from "./dom";
import type { MeetingState } from "./mandate";
import { calendarDay, dayChoices, replaceDaySlots, slotIssue, slotLabel, splitSlot, weekStart } from "./schedule";

const dateFormat = (options: Intl.DateTimeFormatOptions) =>
  new Intl.DateTimeFormat("ru", { ...options, timeZone: "UTC" });
const rangeFormat = dateFormat({ day: "numeric", month: "long" });
const weekday = dateFormat({ weekday: "short" });
const shortDay = dateFormat({ weekday: "short", day: "numeric", month: "short" });
const fullDay = dateFormat({ weekday: "long", day: "numeric", month: "long" });
const shortDate = dateFormat({ day: "numeric", month: "short", year: "numeric" });
const date = (day: string) => new Date(`${day}T00:00:00Z`);
const capitalize = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);
const zoneName = (zone: string) => zone === "Europe/Moscow" ? "Москва" : zone.replaceAll("_", " ");
const dateKey = (value: string) => {
  const [day] = splitSlot(value);
  return /^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isFinite(date(day).getTime()) ? day : "";
};

export function availability(initial: string[], timezone: HTMLInputElement, onChange: () => void, saved: MeetingState | null) {
  let slots = initial.filter(Boolean).map(value => {
    const [day, start, end] = splitSlot(value);
    const finish = value.split("/")[1];
    return end ? `${day}T${start}/${finish?.includes("T") ? finish : end}` : `${day}T${start}`;
  });
  let offset = 0;
  let selected = "";
  let zone = timezone.value.trim();
  const retained = () => saved?.timezone === timezone.value.trim() ? saved.slots : [];
  const weekOffset = (day: string, today: string) =>
    (date(weekStart(day)).getTime() - date(weekStart(today)).getTime()) / (7 * 86400000);
  const node = element("section", undefined, { class: "availability", "aria-labelledby": "availability-title" });
  const title = element("h2", "Доступность", { id: "availability-title" });
  const nav = element("div", undefined, { class: "week-nav" });
  const range = element("p", undefined, { "aria-live": "polite", "aria-atomic": "true" });
  function weekButton(direction: number, label: string) {
    const control = button("", `week-arrow week-arrow-${direction < 0 ? "prev" : "next"}`);
    control.setAttribute("aria-label", label);
    control.onclick = () => {
      offset += direction;
      selected = "";
      render();
    };
    return control;
  }
  nav.append(weekButton(-1, "Предыдущая неделя"), range, weekButton(1, "Следующая неделя"));
  const strip = element("div", undefined, { class: "week-strip" });
  const listHeader = element("div", undefined, { class: "availability-header" });
  const listTitle = element("h3");
  const zoneLabel = button("", "zone-button");
  zoneLabel.onclick = () => {
    timezone.closest("details")!.open = true;
    timezone.focus();
    timezone.select();
  };
  listHeader.append(listTitle, zoneLabel);
  const list = element("div", undefined, { class: "availability-list" });
  const add = button("Добавить время", "text-button add availability-add");
  const priorities = disclosure("Порядок вариантов времени");
  const rankList = element("ol", undefined, { class: "priority-list" });
  priorities.append(element("p", "Первый вариант — самый удобный.", { class: "muted" }), rankList);

  const dialog = element("dialog", undefined, { class: "day-sheet", "aria-labelledby": "day-sheet-title", "aria-describedby": "day-sheet-zone" });
  node.append(title, nav, strip, listHeader, list, add, dialog);

  function render(): void {
    let today: string;
    try {
      zone = timezone.value.trim();
      [today] = dayChoices(zone);
    } catch {
      strip.replaceChildren();
      list.replaceChildren();
      range.textContent = "";
      listTitle.textContent = "Расписание";
      zoneLabel.textContent = "Выберите часовой пояс";
      add.hidden = true;
      return;
    }
    const displayedWeek = calendarDay(weekStart(today), offset * 7);
    const days = Array.from({ length: 7 }, (_, index) => calendarDay(displayedWeek, index));
    const last = days[6]!;
    const formatter = displayedWeek.slice(0, 4) === last.slice(0, 4) ? rangeFormat : shortDate;
    range.textContent = formatter.formatRange(date(displayedWeek), date(last));
    listTitle.textContent = offset === 0 ? "На этой неделе" : "На неделе";
    zoneLabel.textContent = zoneName(zone);
    zoneLabel.setAttribute("aria-label", `Изменить часовой пояс, сейчас ${zoneLabel.textContent}`);
    strip.replaceChildren();
    list.replaceChildren();
    for (const day of days) {
      const current = date(day);
      const times = slots.filter(value => dateKey(value) === day).map(slotLabel).filter(Boolean);
      const label = capitalize(fullDay.format(current));
      const cell = button("", "week-day");
      cell.dataset.day = day;
      cell.setAttribute("aria-label", times.length ? `${label}, вариантов времени: ${times.length}` : label);
      cell.setAttribute("aria-pressed", String(selected === day));
      cell.setAttribute("aria-haspopup", "dialog");
      if (day === today) cell.setAttribute("aria-current", "date");
      cell.disabled = day < today && !slots.some(value => dateKey(value) === day);
      const dots = element("span", undefined, { class: "week-dots", "aria-hidden": "true" });
      for (const time of times) dots.append(element("span"));
      cell.append(element("span", capitalize(weekday.format(current))), element("strong", String(current.getUTCDate())), dots);
      cell.onclick = () => open(day, cell);
      strip.append(cell);

      if (!times.length) continue;
      const row = button("", "availability-row");
      row.dataset.day = day;
      row.setAttribute("aria-haspopup", "dialog");
      const chips = element("span", undefined, { class: "time-chips" });
      chips.append(...times.map(time => element("span", time)));
      row.append(element("span", capitalize(shortDay.format(current))), chips, element("span", undefined, { class: "row-chevron", "aria-hidden": "true" }));
      row.onclick = () => open(day, row);
      list.append(row);
    }
    const addDay = days.find(day => day >= today && !slots.some(value => dateKey(value) === day))
      ?? days.find(day => day >= today);
    add.hidden = !addDay;
    add.onclick = addDay ? () => open(addDay, add) : null;
  }

  function renderPriorities(): void {
    priorities.hidden = slots.length < 2 && slots.every(value => dateKey(value));
    rankList.replaceChildren(...slots.map((value, index) => {
      const row = element("li");
      const day = dateKey(value);
      const clock = slotLabel(value);
      if (day) {
        row.append(element("span", `${shortDate.format(date(day))} · ${clock || "Укажите время"}`));
      } else {
        const input = element("input", undefined, { type: "date", id: `legacy-day-${index}` });
        input.onchange = () => {
          slots[index] = `${input.value}T${value.slice(value.indexOf("T") + 1)}`;
          render();
          renderPriorities();
          rankList.children[index]?.querySelector<HTMLElement>("button:not(:disabled)")?.focus();
          onChange();
        };
        row.append(field(clock ? `Дата для ${clock}` : "Дата варианта", input));
      }
      const actions = element("div", undefined, { class: "row-actions" });
      for (const [direction, label, glyph] of [[-1, "Поднять", "↑"], [1, "Опустить", "↓"]] as const) {
        const move = button(glyph, "icon-button");
        move.setAttribute("aria-label", `${label} вариант времени ${index + 1}`);
        move.disabled = slots[index + direction] === undefined;
        move.onclick = () => {
          slots.splice(index, 1);
          slots.splice(index + direction, 0, value);
          render();
          renderPriorities();
          rankList.children[index + direction]?.querySelector<HTMLElement>("button:not(:disabled)")?.focus();
          onChange();
        };
        actions.append(move);
      }
      if (!day) {
        const remove = button("×", "icon-button");
        remove.setAttribute("aria-label", `Удалить вариант времени ${index + 1}`);
        remove.onclick = () => {
          slots.splice(index, 1);
          render();
          renderPriorities();
          (priorities.hidden ? priorities.closest(".rules")?.querySelector("summary") : priorities.querySelector("summary"))?.focus();
          onChange();
        };
        actions.append(remove);
      }
      row.append(actions);
      return row;
    }));
  }

  function open(day: string, trigger: HTMLButtonElement): void {
    selected = day;
    for (const cell of strip.children) cell.setAttribute("aria-pressed", String((cell as HTMLElement).dataset.day === day));

    const original = slots.flatMap((value, index) => dateKey(value) === day ? [{ index, times: splitSlot(value), nextDay: value.split("/")[1]?.includes("T") ?? false }] : []);
    const entries: { index: number | undefined; input: HTMLInputElement; end: HTMLInputElement; overnight: HTMLInputElement; row: HTMLElement }[] = [];
    const form = element("form", undefined, { class: "day-form" });
    form.noValidate = true;
    const body = element("div", undefined, { class: "day-sheet-body" });
    const heading = element("h2", capitalize(fullDay.format(date(day))), { id: "day-sheet-title", tabindex: "-1" });
    const close = button("×", "icon-button day-close");
    close.setAttribute("aria-label", "Закрыть");
    close.onclick = () => dialog.close();
    const fields = element("div", undefined, { class: original.length ? "day-fields" : "day-fields day-fields-new" });
    const more = button("Ещё время", "text-button add day-more");
    const error = element("p", undefined, { class: "feedback error", role: "alert" });
    const footer = element("div", undefined, { class: "day-sheet-footer" });
    const apply = button(original.length ? "Готово" : "Добавить время", "primary");
    apply.type = "submit";
    let sequence = 0;

    function clearError(): void {
      error.textContent = "";
      fields.querySelector("[aria-invalid]")?.removeAttribute("aria-invalid");
    }
    function appendTime(clock = "", finish = "", nextDay = false, index?: number): HTMLInputElement {
      const input = element("input", undefined, { type: "time", id: `day-clock-${++sequence}`, step: "60", lang: "ru" });
      input.value = clock;
      const end = element("input", undefined, { type: "time", id: `day-end-${sequence}`, step: "60", lang: "ru" });
      end.value = finish;
      const overnight = element("input", undefined, { type: "checkbox", id: `day-overnight-${sequence}` });
      overnight.checked = nextDay;
      const overnightLabel = element("label", undefined, { class: "day-overnight" });
      overnightLabel.append(overnight, "Окончание на следующий день");
      const remove = button("×", "icon-button");
      remove.setAttribute("aria-label", `Удалить время ${sequence}`);
      const actions = element("div", undefined, { class: "day-time-actions" });
      actions.append(overnightLabel, remove);
      const row = element("div", undefined, { class: "day-time" });
      row.append(field("Начало", input), field("Окончание", end), actions);
      const entry = { index, input, end, overnight, row };
      entries.push(entry);
      fields.append(row);
      remove.onclick = () => {
        const position = entries.indexOf(entry);
        entries.splice(position, 1);
        entry.row.remove();
        clearError();
        (entries[position]?.input ?? entries[position - 1]?.input ?? more).focus();
      };
      return input;
    }

    for (const { index, times: [, start, end], nextDay } of original) appendTime(start, end, nextDay, index);
    if (!original.length) appendTime();
    more.onclick = () => appendTime().focus();
    fields.addEventListener("input", clearError);
    let applied = false;
    form.onsubmit = event => {
      event.preventDefault();
      clearError();
      const values = entries.map(({ index, input, end, overnight }) => {
        const previous = index === undefined ? undefined : slots[index];
        const previousFinish = previous?.split("/")[1];
        const finishDay = previousFinish?.includes("T") ? previousFinish.slice(0, 10) : calendarDay(day, 1);
        const finish = overnight.checked && end.value ? `${finishDay}T${end.value}` : end.value;
        const start = `${day}T${input.value}`;
        return !finish && !overnight.checked && previous && !previousFinish ? start : `${start}/${finish}`;
      });
      const issue = slotIssue(values, zone, retained());
      if (issue || (!original.length && !values.length)) {
        error.textContent = issue?.message ?? "Добавьте хотя бы один вариант времени.";
        const entry = issue && entries[issue.index];
        const input = entry && (entry.input.value && (!entry.end.value || (!entry.overnight.checked && entry.end.value <= entry.input.value)) ? entry.end : entry.input);
        if (input) input.setAttribute("aria-invalid", "true");
        (input || more).focus();
        return;
      }
      slots = replaceDaySlots(
        slots,
        original.map(({ index }) => index),
        entries.map(({ index }, position) => ({ index, value: values[position]! })),
      );
      applied = true;
      dialog.close();
      render();
      renderPriorities();
      onChange();
    };

    body.append(close, heading, element("p", zoneName(zone), { class: "muted", id: "day-sheet-zone" }), fields, more, error);
    footer.append(apply);
    form.append(body, footer);
    dialog.replaceChildren(form);
    const viewport = window.visualViewport;
    const fitViewport = () => {
      if (!viewport) return;
      dialog.style.setProperty("--sheet-height", `${viewport.height}px`);
      dialog.style.setProperty("--sheet-bottom", `${Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop)}px`);
    };
    fitViewport();
    viewport?.addEventListener("resize", fitViewport);
    viewport?.addEventListener("scroll", fitViewport);
    dialog.addEventListener("close", () => {
      viewport?.removeEventListener("resize", fitViewport);
      viewport?.removeEventListener("scroll", fitViewport);
      const cell = strip.querySelector<HTMLButtonElement>(`[data-day="${day}"]:not(:disabled)`);
      const row = list.querySelector<HTMLButtonElement>(`[data-day="${day}"]`);
      const target = trigger === add ? add : trigger.classList.contains("availability-row") ? row : cell;
      (applied ? (target && !target.hidden ? target : cell ?? nav.querySelector("button")) : trigger)?.focus({ preventScroll: true });
    }, { once: true });
    dialog.showModal();
    heading.focus();
  }

  dialog.onclick = event => {
    if (event.target === dialog) dialog.close();
  };
  timezone.addEventListener("input", () => {
    offset = 0;
    selected = "";
    render();
  });
  if (saved && slots.length && zone === saved.timezone) {
    const [today] = dayChoices(zone);
    const firstFuture = slots.map(dateKey).filter(day => day >= today).sort()[0];
    if (firstFuture) offset = weekOffset(firstFuture, today);
  }
  render();
  renderPriorities();
  return {
    node, priorities,
    values: () => [...slots],
    check: () => {
      if (!slots.length) {
        add.focus();
        throw new Error("Добавьте хотя бы один вариант времени.");
      }
      const issue = slotIssue(slots, zone, retained());
      if (!issue) return;
      const day = dateKey(slots[issue.index]!);
      if (day) {
        const [today] = dayChoices(zone);
        offset = weekOffset(day, today);
        selected = day;
        render();
        strip.querySelector<HTMLButtonElement>(`[data-day="${day}"]`)?.focus();
      } else {
        timezone.closest("details")!.open = true;
        priorities.open = true;
        rankList.children[issue.index]?.querySelector("input")?.focus();
      }
      throw new Error(issue.message);
    },
  };
}
