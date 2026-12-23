import { dateLocale, t } from "./locale";
import type { CalendarStatus, MeetingPreferences } from "./api";
import { DEFAULT_CALENDAR_SCHEDULE, DEPOSIT_WARNING, formBounds, type CalendarSchedule, type MeetingState } from "./mandate";
import { calendarFreePeriods, dayChoices, minuteLabel } from "./schedule";

import { availability } from "./availability";
import { button, disclosure, element, field } from "./dom";

export { button, disclosure, element, field } from "./dom";

function placeFields(initial: string[], onChange: () => void) {
  const node = element("div", undefined, { class: "ordered-fields" });
  const title = element("div", undefined, { class: "section-title" });
  const add = button(t("editor.add"), "text-button add");
  add.setAttribute("aria-label", t("editor.add_place"));
  title.append(element("h2", t("common.where")), add);
  const list = element("ol");
  const hint = element("p", t("editor.priority_hint"), { class: "muted priority-hint" });
  const entries = (initial.length ? initial : [""]).map(create);

  function create(value: string): HTMLInputElement {
    const input = element("input", undefined, { type: "text", placeholder: t("editor.place_hint") });
    input.value = value;
    return input;
  }

  function render(): void {
    hint.hidden = entries.length < 2;
    list.replaceChildren(...entries.map((input, index) => {
      const row = element("li");
      input.setAttribute("aria-label", t("editor.place_number", { number: index + 1 }));
      if (entries.length > 1) {
        const actions = element("div", undefined, { class: "row-actions" });
        actions.append(element("span", t("editor.option_number", { number: index + 1 }), { class: "muted" }));
        const move = (offset: number, title: string, symbol: string) => {
          if (!entries[index + offset]) return;
          const action = button(symbol, "icon-button");
          action.setAttribute("aria-label", t("editor.move_place", { title, number: index + 1 }));
          action.onclick = () => {
            entries.splice(index, 1);
            entries.splice(index + offset, 0, input);
            render();
            input.closest("li")?.querySelector("button")?.focus();
            onChange();
          };
          actions.append(action);
        };
        move(-1, t("common.move_up"), "↑");
        move(1, t("common.move_down"), "↓");
        const remove = button("×", "icon-button");
        remove.setAttribute("aria-label", t("editor.remove_place", { number: index + 1 }));
        remove.onclick = () => {
          entries.splice(index, 1);
          render();
          (entries[index] ?? entries[index - 1] ?? add).focus();
          onChange();
        };
        actions.append(remove);
        row.append(actions);
      }
      row.append(input);
      return row;
    }));
  }

  add.onclick = () => {
    const input = create("");
    entries.push(input);
    render();
    input.focus();
    onChange();
  };
  node.append(title, list, hint);
  render();
  return {
    node,
    values: () => entries.map(input => input.value.trim()).filter(Boolean),
    check: () => {
      const seen = new Set<string>();
      for (const input of entries) {
        const value = input.value.trim();
        const error = seen.has(value) ? t("editor.duplicate_place") : value ? "" : t("editor.required_place");
        if (error) {
          input.setAttribute("aria-invalid", "true");
          input.focus();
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

export function meetingEditor(
  state: MeetingState,
  onChange: () => void,
  onPreferenceChange: (changes: Partial<MeetingPreferences>) => void,
  saved: MeetingState | null = null,
  previousSlots: string[] = [],
) {
  const node = element("div", undefined, { class: "meeting-editor" });
  const timezone = element("input", undefined, {
    id: "timezone", value: state.timezone, spellcheck: "false", autocapitalize: "none", list: "timezones",
  });
  const zones = element("datalist", undefined, { id: "timezones" });
  for (const zone of new Set([state.timezone, "UTC", ...(Intl.supportedValuesOf?.("timeZone") ?? [])])) {
    zones.append(element("option", undefined, { value: zone }));
  }
  const slots = availability(state.slots, timezone, onChange, saved, previousSlots);
  const calendarMode = toggle(t("calendar.source"), t("calendar.source_hint"), Boolean(state.calendar_schedule));
  calendarMode.input.id = "calendar-source";
  const calendarControls = element("section", undefined, { class: "availability calendar-work-hours" });
  const selectedSchedule = state.calendar_schedule ?? DEFAULT_CALENDAR_SCHEDULE;
  const weekdays = Array.from({ length: 7 }, (_, index) => {
    const input = element("input", undefined, { type: "checkbox" });
    input.checked = selectedSchedule.weekdays.includes(index);
    const label = new Intl.DateTimeFormat(dateLocale, { weekday: "short", timeZone: "UTC" })
      .format(new Date(Date.UTC(2026, 11, 21 + index)));
    const node = element("label", undefined, { class: "calendar-work-day" });
    node.append(element("span", label), input);
    return { input, node };
  });
  const days = element("div", undefined, { class: "calendar-work-days" });
  days.append(...weekdays.map(({ node }) => node));
  const startHour = element("input", undefined, { type: "time", value: minuteLabel(selectedSchedule.start_minute), required: "" });
  const endHour = element("input", undefined, { type: "time", value: minuteLabel(selectedSchedule.end_minute % 1440), required: "" });
  const hours = element("div", undefined, { class: "field-grid" });
  hours.append(field(t("calendar.work_start"), startHour), field(t("calendar.work_end"), endHour));
  const freePreview = element("div", undefined, { class: "availability-list", role: "status" });
  calendarControls.append(element("h2", t("calendar.work_hours")), days, hours,
    element("h3", t("calendar.free_next_week")), freePreview);
  let calendar: CalendarStatus = { connected: false };
  const parseMinutes = (value: string) => value ? Number(value.slice(0, 2)) * 60 + Number(value.slice(3)) : NaN;
  const calendarSchedule = (): CalendarSchedule => ({
    weekdays: weekdays.flatMap(({ input }, index) => input.checked ? [index] : []),
    start_minute: parseMinutes(startHour.value),
    end_minute: endHour.value === "00:00" ? 1440 : parseMinutes(endHour.value),
  });
  function renderCalendarMode(): void {
    const enabled = calendarMode.input.checked;
    calendarMode.node.hidden = !calendar.connected && !enabled;
    calendarControls.hidden = !enabled;
    slots.node.hidden = slots.priorities.hidden = enabled;
    keep.node.hidden = enabled;
    freePreview.replaceChildren();
    if (!enabled) return;
    const schedule = calendarSchedule();
    if (!calendar.connected || !calendar.complete || !calendar.checked_at) {
      freePreview.append(element("p", t("calendar.exact_required"), { class: "muted" }));
      return;
    }
    if (!schedule.weekdays.length || !(schedule.start_minute < schedule.end_minute)) return;
    try {
      const zone = timezone.value.trim();
      const dateFormat = new Intl.DateTimeFormat(dateLocale, { timeZone: zone, day: "numeric", month: "short", weekday: "short" });
      const timeFormat = new Intl.DateTimeFormat(dateLocale, { timeZone: zone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
      const lower = Date.parse(calendar.checked_from ?? calendar.checked_at);
      const upper = calendar.checked_until ? Date.parse(calendar.checked_until) : lower + 7 * 86400000;
      const free = calendarFreePeriods(schedule, zone, [...(calendar.busy_intervals ?? []), ...(calendar.reserved_intervals ?? [])])
        .map(([start, end]) => [Math.max(start, lower), Math.min(end, upper)] as const)
        .filter(([start, end]) => end > start);
      if (!free.length) freePreview.append(element("p", t("calendar.no_free"), { class: "muted" }));
      for (const [start, end] of free) {
        const row = element("div", undefined, { class: "calendar-free-period" });
        const day = dateFormat.format(start);
        const finish = dateFormat.format(end) === day ? timeFormat.format(end) : "24:00";
        row.append(element("span", day), element("strong", `${timeFormat.format(start)}–${finish}`));
        freePreview.append(row);
      }
    } catch {
      freePreview.append(element("p", t("calendar.work_hours_error"), { class: "muted" }));
    }
  }
  calendarMode.input.addEventListener("change", renderCalendarMode);
  calendarControls.addEventListener("input", renderCalendarMode);
  timezone.addEventListener("input", renderCalendarMode);
  const places = placeFields(state.places, onChange);
  const rules = element("div", undefined, { class: "rules" });
  const confirm = toggle(t("editor.confirm"), "", state.confirm_before_agreeing);
  const describeConfirmation = () => {
    confirm.hint.textContent = confirm.input.checked
      ? t("editor.confirm_manual")
      : t("editor.confirm_auto");
  };
  describeConfirmation();
  const autoTitle = toggle(t("editor.auto_title"), t("editor.auto_title_hint"), false);
  const privacy = toggle(t("editor.private_schedule"), t("editor.private_schedule_hint"), state.private_calendar ?? false);
  const keep = toggle(t("editor.renew_terms"), "", state.keep_across_weeks ?? false);
  const describeKeep = () => {
    keep.hint.textContent = keep.input.checked
      ? t("editor.renew_on")
      : t("editor.renew_off");
  };
  const advanced = disclosure(t("editor.advanced"));
  const advancedContent = element("div", undefined, { class: "disclosure-content" });
  const zoneField = field(t("common.timezone"), timezone);
  advancedContent.append(zoneField, zones, privacy.node);
  advanced.append(advancedContent);
  describeKeep();
  const switches = {
    auto_meeting_title: autoTitle.input,
    confirm_before_agreeing: confirm.input,
    private_calendar: privacy.input,
    keep_across_weeks: keep.input,
  };
  const preferenceKeys = Object.keys(switches) as (keyof typeof switches)[];
  for (const key of preferenceKeys) {
    const input = switches[key];
    input.addEventListener("change", () => {
      describeConfirmation();
      describeKeep();
      onPreferenceChange({ [key]: input.checked });
    });
  }
  const duration = numberInput("default-duration", 30, 1, 720);
  const minimum = numberInput("minimum-duration", 15, 1, 720);
  const timeout = numberInput("confirmation-timeout", 2880, 1, 10080);
  const numbers = {
    default_duration_minutes: duration,
    minimum_duration_minutes: minimum,
    confirmation_timeout_minutes: timeout,
  };
  const numberKeys = Object.keys(numbers) as (keyof typeof numbers)[];
  for (const key of numberKeys) {
    const input = numbers[key];
    input.addEventListener("change", () => {
      if (key === "confirmation_timeout_minutes") {
        if (input.reportValidity() && Number.isInteger(input.valueAsNumber)) {
          onPreferenceChange({ [key]: input.valueAsNumber });
        }
        return;
      }
      input.setCustomValidity(duration.valueAsNumber < minimum.valueAsNumber
        ? t("editor.min_duration_error")
        : "");
      const valid = input.reportValidity();
      input.setCustomValidity("");
      if (valid && [duration, minimum].every(value =>
        value.validity.valid && Number.isInteger(value.valueAsNumber))) {
        onPreferenceChange({
          default_duration_minutes: duration.valueAsNumber,
          minimum_duration_minutes: minimum.valueAsNumber,
        });
      }
    });
  }
  rules.append(
    confirm.node,
    autoTitle.node,
    keep.node,
    field(t("editor.duration"), duration),
    field(t("editor.minimum_duration"), minimum, t("editor.minimum_duration_hint")),
    field(t("editor.confirm_timeout"), timeout, t("editor.confirm_timeout_hint")),
    advanced,
  );

  const bounds = formBounds(saved?.max_rounds);
  const preferences = disclosure(t("editor.preferences"));
  const extra = element("div", undefined, { class: "disclosure-content" });
  const excluded = element("textarea", state.excluded.join("\n"), { id: "excluded", rows: "2" });
  const weight = element("input", undefined, {
    id: "weight", type: "range", min: "0", max: "100", value: String(state.time_weight),
  });
  const weighting = element("output", undefined, { for: "weight", class: "weighting" });
  const updateWeight = () => {
    weighting.textContent = t("editor.weighting", { time: weight.value, place: 100 - weight.valueAsNumber });
  };
  weight.addEventListener("input", updateWeight);
  updateWeight();
  const reservation = numberInput("reservation", state.reservation, bounds.reservation.min, bounds.reservation.max, "any");
  const rounds = numberInput("rounds", state.max_rounds, bounds.maxRounds.min, bounds.maxRounds.max);
  const limits = element("div", undefined, { class: "field-grid" });
  limits.append(
    field(t("editor.score"), reservation, t("editor.score_hint")),
    field(t("editor.rounds"), rounds, t("editor.rounds_hint")),
  );
  extra.append(
    field(t("common.excluded_places"), excluded, t("editor.excluded_hint")),
    field(t("common.time_priority"), weight),
    weighting,
    limits,
  );
  preferences.append(extra);

  const depositSection = disclosure(t("common.deposit"));
  const deposit = numberInput("deposit", state.deposit_stars ?? 0, bounds.deposit.min, bounds.deposit.max);
  const depositContent = element("div", undefined, { class: "disclosure-content" });
  depositContent.append(field(t("editor.deposit_amount"), deposit, t("editor.deposit_hint")), element("p", DEPOSIT_WARNING, { class: "notice" }));
  depositSection.append(depositContent);
  advancedContent.append(slots.priorities, preferences, depositSection);
  node.append(calendarMode.node, calendarControls, slots.node, places.node, rules);
  renderCalendarMode();
  node.addEventListener("input", (event) => {
    if ((event.target as HTMLElement).closest(".day-sheet")) return;
    node.querySelectorAll("[aria-invalid]").forEach(input => input.removeAttribute("aria-invalid"));
    onChange();
  });

  return {
    node,
    setCalendar: (status: CalendarStatus) => {
      calendar = status;
      slots.setCalendar(status);
      renderCalendarMode();
    },
    setPreferences: (preferences: Partial<MeetingPreferences>) => {
      for (const key of preferenceKeys) {
        const value = preferences[key];
        if (value !== undefined) switches[key].checked = value;
      }
      for (const key of numberKeys) {
        const value = preferences[key];
        if (value !== undefined) numbers[key].valueAsNumber = value;
      }
      describeConfirmation();
      describeKeep();
    },
    setPreferencesDisabled: (disabled: boolean) => {
      for (const input of Object.values(switches)) input.disabled = disabled;
      for (const input of Object.values(numbers)) input.disabled = disabled;
    },
    check: () => {
      try {
        dayChoices(timezone.value.trim());
      } catch {
        advanced.open = true;
        timezone.focus();
        throw new Error(t("editor.timezone_error"));
      }
      if (calendarMode.input.checked) {
        const schedule = calendarSchedule();
        if (!calendar.connected || !schedule.weekdays.length || !(schedule.start_minute < schedule.end_minute)) {
          throw new Error(t("calendar.work_hours_error"));
        }
      } else slots.check();
      places.check();
      for (const input of [reservation, rounds, deposit]) {
        if (input.value && input.validity.valid) continue;
        advanced.open = true;
        (input === deposit ? depositSection : preferences).open = true;
        input.setAttribute("aria-invalid", "true");
        input.focus();
        throw new Error(t("editor.range_error", { min: input.min, max: input.max }));
      }
    },
    current: (includePast = false) => ({
      slots: calendarMode.input.checked ? [] : slots.values(includePast),
      timezone: timezone.value.trim(),
      places: places.values(),
      excluded: excluded.value.split("\n").map((line) => line.trim()).filter(Boolean),
      time_weight: weight.valueAsNumber,
      reservation: reservation.valueAsNumber,
      max_rounds: rounds.valueAsNumber,
      confirm_before_agreeing: confirm.input.checked,
      private_calendar: privacy.input.checked,
      keep_across_weeks: keep.input.checked,
      deposit_stars: deposit.valueAsNumber,
      ...(calendarMode.input.checked ? { calendar_schedule: calendarSchedule() } : {}),
    }),
  };
}
