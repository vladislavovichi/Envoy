import { dateLocale, locale, t } from "./locale";
import { button, disclosure, element, field, revealDisclosure } from "./dom";
import { zonedIso, type MeetingState } from "./mandate";
import type { CalendarStatus } from "./api";
import { icon } from "./icons";
import { calendarDay, copyWeekSlots, dayChoices, isPastWeekSlot, replaceDaySlots, slotIssue, slotLabel, splitSlot, weekStart } from "./schedule";

const dateFormat = (options: Intl.DateTimeFormatOptions) =>
  new Intl.DateTimeFormat(dateLocale, { ...options, timeZone: "UTC" });
const rangeFormat = dateFormat({ day: "numeric", month: "long" });
const weekday = dateFormat({ weekday: "short" });
const shortDay = dateFormat({ weekday: "short", day: "numeric", month: "short" });
const fullDay = dateFormat({ weekday: "long", day: "numeric", month: "long" });
const shortDate = dateFormat({ day: "numeric", month: "short", year: "numeric" });
const date = (day: string) => new Date(`${day}T00:00:00Z`);
const capitalize = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);
const zoneName = (zone: string) => zone === "Europe/Moscow" ? t("availability.moscow") : zone.replaceAll("_", " ");
const dateKey = (value: string) => {
  const [day] = splitSlot(value);
  return /^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isFinite(date(day).getTime()) ? day : "";
};

export function availability(
  initial: string[], timezone: HTMLInputElement, onChange: () => void, saved: MeetingState | null,
  previousSlots: string[],
) {
  let slots = initial.filter(Boolean).map(value => {
    const [day, start, end] = splitSlot(value);
    const finish = value.split("/")[1];
    return end ? `${day}T${start}/${finish?.includes("T") ? finish : end}` : `${day}T${start}`;
  });
  let calendar: CalendarStatus = { connected: false };
  let offset = 0;
  let selected = "";
  let zone = timezone.value.trim();
  let monday = "";
  const retained = () => saved?.timezone === timezone.value.trim() ? saved.slots : [];
  const weekOffset = (day: string, today: string) =>
    (date(weekStart(day)).getTime() - date(weekStart(today)).getTime()) / (7 * 86400000);
  const node = element("section", undefined, { class: "availability", "aria-labelledby": "availability-title" });
  const title = element("h2", t("availability.title"), { id: "availability-title" });
  const nav = element("div", undefined, { class: "week-nav" });
  const range = element("p", undefined, { "aria-live": "polite", "aria-atomic": "true" });
  const viewport = element("div", undefined, { class: "week-viewport" });
  const strip = element("div", undefined, { class: "week-strip" });
  viewport.append(strip);
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  let settle: Animation | undefined;
  let swipe: { id: number; x: number; y: number; start: number; origin?: number } | undefined;
  let suppressTap = false;

  function settleWeek(from: number): void {
    settle?.cancel();
    strip.style.removeProperty("--week-drag");
    if (reducedMotion.matches || !from) return;
    settle = strip.animate(
      { transform: [`translateX(${from}px)`, "translateX(0)"] },
      { duration: 180, easing: "cubic-bezier(.2, .75, .25, 1)" },
    );
  }

  function moveWeek(direction: number): void {
    swipe = undefined;
    const restoreFocus = strip.contains(document.activeElement);
    offset += direction;
    selected = "";
    render();
    settleWeek(direction * 24);
    if (restoreFocus) (direction < 0 ? previousWeek : nextWeek).focus({ preventScroll: true });
  }

  function weekButton(direction: number, label: string) {
    const control = button("", `week-arrow week-arrow-${direction < 0 ? "prev" : "next"}`);
    control.setAttribute("aria-label", label);
    control.onclick = () => moveWeek(direction);
    return control;
  }
  const previousWeek = weekButton(-1, t("availability.previous_week"));
  const nextWeek = weekButton(1, t("availability.next_week"));
  nav.append(previousWeek, range, nextWeek);
  viewport.addEventListener("pointerdown", event => {
    if (!event.isPrimary) return;
    suppressTap = false;
    if (event.pointerType !== "touch" || !strip.childElementCount) return;
    swipe = { id: event.pointerId, x: event.clientX, y: event.clientY, start: event.timeStamp };
  });
  viewport.addEventListener("pointermove", event => {
    if (swipe?.id !== event.pointerId) return;
    const dx = event.clientX - swipe.x;
    const dy = event.clientY - swipe.y;
    if (swipe.origin === undefined) {
      if (Math.abs(dy) > 8 && Math.abs(dy) >= Math.abs(dx)) swipe = undefined;
      if (!swipe || Math.abs(dx) <= 8) return;
      const transform = getComputedStyle(strip).transform;
      swipe.origin = transform === "none" ? 0 : new DOMMatrix(transform).m41;
      suppressTap = true;
      viewport.setPointerCapture(event.pointerId);
      settle?.cancel();
    }
    strip.style.setProperty("--week-drag", `${Math.max(-24, Math.min(24, swipe.origin + dx * .35))}px`);
  });
  function finishSwipe(event: PointerEvent): void {
    if (swipe?.id !== event.pointerId) return;
    const { origin, x, start } = swipe;
    swipe = undefined;
    if (origin === undefined) return;
    const dx = event.clientX - x;
    const distance = Math.abs(dx);
    if (event.type === "pointerup" && (distance >= 40 || (distance >= 20 && event.timeStamp - start < 180))) {
      moveWeek(dx < 0 ? 1 : -1);
    } else {
      settleWeek(parseFloat(strip.style.getPropertyValue("--week-drag")) || 0);
    }
  }
  viewport.addEventListener("pointerup", finishSwipe);
  viewport.addEventListener("pointercancel", finishSwipe);
  viewport.addEventListener("lostpointercapture", event => {
    if (event.target === viewport) finishSwipe(event);
  });
  viewport.addEventListener("click", event => {
    if (!suppressTap || !event.detail) return;
    event.preventDefault();
    event.stopPropagation();
  }, { capture: true });
  const listHeader = element("div", undefined, { class: "availability-header" });
  const listTitle = element("h3");
  const zoneLabel = button("", "zone-button");
  zoneLabel.onclick = () => {
    revealDisclosure(timezone.closest("details")!);
    timezone.focus();
    timezone.select();
  };
  listHeader.append(listTitle, zoneLabel);
  const list = element("div", undefined, { class: "availability-list" });
  const add = button(t("availability.add_time"), "text-button add availability-add");
  const previous = element("div", undefined, { class: "previous-schedule" });
  const copy = button("", "secondary week-copy");
  previous.append(element("p", t("availability.previous_filled"), { class: "muted" }), copy);
  const priorities = disclosure(t("common.time_priority"));
  const rankList = element("ol", undefined, { class: "priority-list" });
  priorities.append(element("p", t("availability.priority_hint"), { class: "muted" }), rankList);

  const dialog = element("dialog", undefined, { class: "day-sheet", "aria-labelledby": "day-sheet-title", "aria-describedby": "day-sheet-zone" });
  node.append(title, nav, viewport, listHeader, list, add, previous, dialog);

  function render(): void {
    let today: string;
    try {
      zone = timezone.value.trim();
      [today] = dayChoices(zone);
    } catch {
      strip.replaceChildren();
      list.replaceChildren();
      range.textContent = "";
      listTitle.textContent = t("availability.schedule");
      zoneLabel.textContent = t("availability.select_timezone");
      add.hidden = true;
      previous.hidden = true;
      return;
    }
    monday = weekStart(today);
    const displayedWeek = calendarDay(monday, offset * 7);
    const previousMonday = calendarDay(monday, -7);
    const history = [...new Map(
      [...previousSlots, ...slots].map(value => [value.split("/")[0], value]),
    ).values()].filter(value => dateKey(value) >= previousMonday && dateKey(value) < monday);
    const visibleSlots = offset === -1 ? history : slots;
    const days = Array.from({ length: 7 }, (_, index) => calendarDay(displayedWeek, index));
    const last = days[6]!;
    const formatter = displayedWeek.slice(0, 4) === last.slice(0, 4) ? rangeFormat : shortDate;
    range.textContent = formatter.formatRange(date(displayedWeek), date(last));
    listTitle.textContent = offset === 0 ? t("availability.this_week")
      : offset === -1 ? t("availability.last_week") : t("availability.week");
    zoneLabel.textContent = zoneName(zone);
    zoneLabel.setAttribute("aria-label", t("availability.change_timezone", { timezone: zoneLabel.textContent }));
    strip.replaceChildren();
    list.replaceChildren();
    const busyTime = new Intl.DateTimeFormat(dateLocale, { timeZone: zone, hour: "2-digit", minute: "2-digit" });
    const busyDay = new Intl.DateTimeFormat("sv-SE", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" });
    for (const day of days) {
      const current = date(day);
      const daySlots = visibleSlots.filter(value => dateKey(value) === day && slotLabel(value));
      const times = daySlots.map(slotLabel);
      const label = capitalize(fullDay.format(current));
      const cell = button("", "week-day");
      cell.dataset.day = day;
      cell.setAttribute("aria-label", times.length ? t("availability.date_options", { date: label, count: times.length }) : label);
      cell.setAttribute("aria-pressed", String(selected === day));
      if (day === today) cell.setAttribute("aria-current", "date");
      cell.disabled = offset < 0 || (day < today && !times.length);
      if (!cell.disabled) cell.setAttribute("aria-haspopup", "dialog");
      const dots = element("span", undefined, { class: "week-dots", "aria-hidden": "true" });
      for (const time of times) dots.append(element("span"));
      cell.append(element("span", capitalize(weekday.format(current))), element("strong", String(current.getUTCDate())), dots);
      cell.onclick = () => open(day, cell);
      strip.append(cell);

      const chips = element("span", undefined, { class: "time-chips" });
      chips.append(...daySlots.map(value => {
        const chip = element("span", slotLabel(value));
        if (offset >= 0 && calendar.connected && calendar.busy_intervals?.length) {
          const [, start, end] = splitSlot(value);
          try {
            const begins = Date.parse(zonedIso(`${day}T${start}`, zone));
            const finish = value.split("/")[1];
            const ends = end ? Date.parse(zonedIso(finish?.includes("T") ? finish : `${day}T${end}`, zone)) : begins + 1000;
            const blocked = calendar.busy_intervals.some(([from, to]) => calendar.complete
              ? begins < Date.parse(to) && ends > Date.parse(from)
              : begins === Date.parse(from) && ends === Date.parse(to));
            if (blocked) {
              chip.classList.add("calendar-conflict");
              chip.append(element("small", t("calendar.conflict")));
            }
          } catch { /* Invalid draft entries are handled by validation. */ }
        }
        return chip;
      }));
      const row = offset < 0 ? element("div", undefined, { class: "availability-row past" }) : button("", "availability-row");
      row.append(element("span", capitalize(shortDay.format(current))), chips);
      if (row instanceof HTMLButtonElement) {
        row.dataset.day = day;
        row.setAttribute("aria-haspopup", "dialog");
        row.append(element("span", undefined, { class: "row-chevron", "aria-hidden": "true" }));
        row.onclick = () => open(day, row);
      }
      if (times.length) list.append(row);
      if (offset >= 0 && calendar.connected && calendar.complete && calendar.busy_intervals?.length) {
        const blocked = calendar.busy_intervals.flatMap(([start, end]) => {
          const begins = Date.parse(start);
          const ends = Date.parse(end);
          const first = busyDay.format(begins);
          if (day < first || day > busyDay.format(ends - 1)) return [];
          const from = day === first ? busyTime.format(begins) : "00:00";
          const to = day === busyDay.format(ends) ? busyTime.format(ends) : "24:00";
          return [`${from}–${to}`];
        });
        if (blocked.length) {
          const busyRow = element("div", undefined, { class: "availability-row calendar-busy-row" });
          const label = element("span", capitalize(shortDay.format(current)));
          label.append(element("small", t("calendar.busy_day")));
          const busyChips = element("span", undefined, { class: "time-chips" });
          busyChips.append(...blocked.map(time => element("span", time, { class: "calendar-conflict" })));
          busyRow.append(label, busyChips);
          list.append(busyRow);
        }
      }
    }
    const addDay = days.find(day => day >= today && !slots.some(value => dateKey(value) === day))
      ?? days.find(day => day >= today);
    add.hidden = !addDay;
    add.onclick = addDay ? () => open(addDay, add) : null;
    previous.hidden = offset !== -1 || !history.some(value => slotLabel(value));
    if (!previous.hidden) {
      const now = Date.now();
      const currentWeek = copyWeekSlots(history, 7, zone, now);
      const target = currentWeek.length ? 0 : 1;
      const candidates = target === 0 ? currentWeek : copyWeekSlots(history, 14, zone, now);
      const starts = new Set(slots.map(value => value.split("/")[0]));
      const additions = candidates.filter(value => !starts.has(value.split("/")[0]));
      copy.replaceChildren(icon("calendar", 18), document.createTextNode(t(target === 0 ? "availability.copy_this_week" : "availability.copy_next_week")));
      copy.disabled = !additions.length;
      copy.onclick = () => {
        slots.push(...additions);
        offset = target;
        selected = dateKey(additions[0]!);
        render();
        strip.querySelector<HTMLButtonElement>(`[data-day="${selected}"]`)?.focus();
        onChange();
      };
    }
    renderPriorities();
  }

  function renderPriorities(): void {
    const indices = slots.flatMap((slot, index) => isPastWeekSlot(slot, monday) ? [] : [index]);
    priorities.hidden = indices.length < 2 && indices.every(index => dateKey(slots[index]!));
    rankList.replaceChildren(...indices.map((index, rank) => {
      const value = slots[index]!;
      const row = element("li");
      const day = dateKey(value);
      const clock = slotLabel(value);
      if (day) {
        row.append(element("span", `${shortDate.format(date(day))} · ${clock || t("availability.enter_time")}`));
      } else {
        const input = element("input", undefined, { type: "date", id: `legacy-day-${index}` });
        input.onchange = () => {
          slots[index] = `${input.value}T${value.slice(value.indexOf("T") + 1)}`;
          render();
          rankList.children[rank]?.querySelector<HTMLElement>("button:not(:disabled)")?.focus();
          onChange();
        };
        row.append(field(clock ? t("availability.date_for", { clock }) : t("availability.option_date"), input));
      }
      const actions = element("div", undefined, { class: "row-actions" });
      for (const [direction, label, glyph] of [[-1, t("common.move_up"), "↑"], [1, t("common.move_down"), "↓"]] as const) {
        const move = button(glyph, "icon-button");
        move.setAttribute("aria-label", t("availability.move_option", { label, number: rank + 1 }));
        const destination = indices[rank + direction];
        move.disabled = destination === undefined;
        move.onclick = () => {
          if (destination === undefined) return;
          slots.splice(index, 1);
          slots.splice(destination, 0, value);
          render();
          rankList.children[rank + direction]?.querySelector<HTMLElement>("button:not(:disabled)")?.focus();
          onChange();
        };
        actions.append(move);
      }
      if (!day) {
        const remove = button("×", "icon-button");
        remove.setAttribute("aria-label", t("availability.remove_option", { number: rank + 1 }));
        remove.onclick = () => {
          slots.splice(index, 1);
          render();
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
    close.setAttribute("aria-label", t("common.close"));
    close.onclick = () => dialog.close();
    const fields = element("div", undefined, { class: original.length ? "day-fields" : "day-fields day-fields-new" });
    const more = button(t("availability.add_more"), "text-button add day-more");
    const error = element("p", undefined, { class: "feedback error", role: "alert" });
    const footer = element("div", undefined, { class: "day-sheet-footer" });
    const apply = button(original.length ? t("availability.done") : t("availability.add_time"), "primary");
    apply.type = "submit";
    let sequence = 0;

    function clearError(): void {
      error.textContent = "";
      fields.querySelector("[aria-invalid]")?.removeAttribute("aria-invalid");
    }
    function appendTime(clock = "", finish = "", nextDay = false, index?: number): HTMLInputElement {
      const input = element("input", undefined, { type: "time", id: `day-clock-${++sequence}`, step: "60", lang: locale });
      input.value = clock;
      const end = element("input", undefined, { type: "time", id: `day-end-${sequence}`, step: "60", lang: locale });
      end.value = finish;
      const overnight = element("input", undefined, { type: "checkbox", id: `day-overnight-${sequence}` });
      overnight.checked = nextDay;
      const overnightLabel = element("label", undefined, { class: "day-overnight" });
      overnightLabel.append(overnight, t("availability.overnight"));
      const remove = button("×", "icon-button");
      remove.setAttribute("aria-label", t("availability.remove_time", { sequence }));
      const actions = element("div", undefined, { class: "day-time-actions" });
      actions.append(overnightLabel, remove);
      const row = element("div", undefined, { class: "day-time" });
      row.append(field(t("availability.start"), input), field(t("availability.end"), end), actions);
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
        error.textContent = issue?.message ?? t("common.time_required");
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
      onChange();
    };

    body.append(heading, close, element("p", zoneName(zone), { class: "muted", id: "day-sheet-zone" }), fields, more, error);
    footer.append(apply);
    form.append(body, footer);
    dialog.replaceChildren(form);
    dialog.addEventListener("close", () => {
      const cell = strip.querySelector<HTMLButtonElement>(`[data-day="${day}"]:not(:disabled)`);
      const row = list.querySelector<HTMLButtonElement>(`[data-day="${day}"]`);
      const target = trigger === add ? add : trigger.classList.contains("availability-row") ? row : cell;
      (applied ? (target && !target.hidden ? target : cell ?? nav.querySelector("button")) : trigger)?.focus({ preventScroll: true });
    }, { once: true });
    dialog.showModal();
    heading.focus({ preventScroll: true });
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
  return {
    node, priorities,
    setCalendar: (status: CalendarStatus) => { calendar = status; render(); },
    values: (includePast = false) => includePast ? [...slots] : slots.filter(value => !isPastWeekSlot(value, monday)),
    check: () => {
      const [today] = dayChoices(zone);
      monday = weekStart(today);
      const active = slots.filter(value => !isPastWeekSlot(value, monday));
      if (!active.length) {
        offset = 0;
        render();
        add.focus();
        throw new Error(t("common.time_required"));
      }
      const issue = slotIssue(active, zone, retained());
      if (!issue) return;
      const day = dateKey(active[issue.index]!);
      if (day) {
        offset = weekOffset(day, today);
        selected = day;
        render();
        strip.querySelector<HTMLButtonElement>(`[data-day="${day}"]`)?.focus();
      } else {
        revealDisclosure(timezone.closest("details")!);
        revealDisclosure(priorities);
        rankList.children[issue.index]?.querySelector("input")?.focus();
      }
      throw new Error(issue.message);
    },
  };
}
