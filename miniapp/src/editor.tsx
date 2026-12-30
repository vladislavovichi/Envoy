import { useEffect, useImperativeHandle, useLayoutEffect, useRef, useState, type Ref, type ReactNode } from "react";
import type { MeetingPreferences, CalendarStatus } from "./api";
import { Availability, normalizeSlots, Priorities, type AvailabilityFocus } from "./availability";
import { CalendarFreePeriods } from "./calendar";
import { locale, t } from "./locale";
import { DEFAULT_CALENDAR_SCHEDULE, DEPOSIT_WARNING, formBounds, validCalendarSchedule, type MeetingState } from "./mandate";
import { dayChoices, isPastWeekSlot, minuteLabel, slotIssue, weekdayLabel, weekStart } from "./schedule";
import { Button, Disclosure, Field, revealDisclosure } from "./ui";

export type EditorHandle = {
  current: (includePast?: boolean) => MeetingState;
  check: () => void;
  setPreferences: (preferences: Partial<MeetingPreferences>) => void;
};

const preferenceNumbers = [
  ["default_duration_minutes", "default-duration", "editor.duration", 720],
  ["minimum_duration_minutes", "minimum-duration", "editor.minimum_duration", 720, "editor.minimum_duration_hint"],
  ["confirmation_timeout_minutes", "confirmation-timeout", "editor.confirm_timeout", 10080, "editor.confirm_timeout_hint"],
] as const;
type NumberPreference = typeof preferenceNumbers[number][0];
const numberText = (value: number | undefined) => value === undefined ? "" : String(value);
const numeric = (value: string) => value.trim() ? Number(value) : NaN;

function Toggle({ label, hint, checked, disabled, onChange }: {
  label: string; hint: string; checked: boolean; disabled: boolean; onChange: (value: boolean) => void;
}) {
  return <label className="toggle"><span><strong>{label}</strong><small className="muted">{hint}</small></span>
    <input type="checkbox" role="switch" checked={checked} disabled={disabled}
      onChange={event => onChange(event.currentTarget.checked)} /></label>;
}

export function MeetingEditor({ ref, initial, preferences, saved, previousSlots, calendar, disabled, onChange, onCalendarModeChange, onPreferenceChange, children }:
  { ref: Ref<EditorHandle>; initial: MeetingState; preferences: MeetingPreferences; saved: MeetingState | null;
    previousSlots: string[]; calendar: CalendarStatus; disabled: boolean; onChange: () => void;
    onCalendarModeChange: (enabled: boolean) => void;
    onPreferenceChange: (changes: Partial<MeetingPreferences>) => void; children: ReactNode }) {
  const [calendarMode, setCalendarMode] = useState(Boolean(initial.calendar_schedule));
  const [schedule, setSchedule] = useState(initial.calendar_schedule ?? DEFAULT_CALENDAR_SCHEDULE);
  useEffect(() => onCalendarModeChange(calendarMode), [calendarMode, onCalendarModeChange]);
  const [values, setValues] = useState(initial);
  const [slots, setSlots] = useState(() => normalizeSlots(initial.slots));
  const [places, setPlaces] = useState(() => (initial.places.length ? initial.places : [""]).map((value, id) => ({ value, id })));
  const sequence = useRef(places.length);
  const [removed, setRemoved] = useState<{ place: typeof places[number]; index: number }>();
  const [placeStatus, setPlaceStatus] = useState("");
  const [deviceZone] = useState(() => Intl.DateTimeFormat().resolvedOptions().timeZone);
  const [excluded, setExcluded] = useState(initial.excluded.join("\n"));
  const [numbers, setNumbers] = useState({
    reservation: numberText(initial.reservation), max_rounds: numberText(initial.max_rounds), deposit_stars: numberText(initial.deposit_stars ?? 0),
    default_duration_minutes: numberText(preferences.default_duration_minutes),
    minimum_duration_minutes: numberText(preferences.minimum_duration_minutes),
    confirmation_timeout_minutes: numberText(preferences.confirmation_timeout_minutes),
  });
  const [autoTitle, setAutoTitle] = useState(preferences.auto_meeting_title);
  const [invalid, setInvalid] = useState("");
  const [placeFocus, setPlaceFocus] = useState<{ id: number; button?: boolean }>();
  const [availabilityFocus, setAvailabilityFocus] = useState<AvailabilityFocus>();
  const [invalidIndex, setInvalidIndex] = useState<number>();
  const editor = useRef<HTMLDivElement>(null);
  const timezone = useRef<HTMLInputElement>(null);
  const advanced = useRef<HTMLDetailsElement>(null);
  const custom = useRef<HTMLDetailsElement>(null);
  const depositSection = useRef<HTMLDetailsElement>(null);
  const priorities = useRef<HTMLDetailsElement>(null);
  const zone = values.timezone.trim();
  const bounds = formBounds(saved?.max_rounds);
  const [zones] = useState(() => [...new Set([initial.timezone, "UTC", ...(Intl.supportedValuesOf?.("timeZone") ?? [])])]);

  function changed() {
    setInvalid("");
    setInvalidIndex(undefined);
    onChange();
  }
  function changeValues(patch: Partial<MeetingState>) {
    setValues(current => ({ ...current, ...patch }));
    changed();
  }
  function changeSlots(next: string[]) {
    setSlots(next);
    changed();
  }
  function changePlaces(next: typeof places) {
    setPlaces(next);
    setPlaceStatus("");
    changed();
  }
  function movePlace(index: number, offset: number, button: boolean) {
    if (!places[index + offset]) return;
    const next = [...places];
    const [entry] = next.splice(index, 1);
    next.splice(index + offset, 0, entry!);
    changePlaces(next);
    setPlaceFocus({ id: entry!.id, button });
    setPlaceStatus(t("editor.moved", { number: index + offset + 1 }));
  }

  useLayoutEffect(() => {
    if (!placeFocus) return;
    const row = editor.current?.querySelector(`[data-place="${placeFocus.id}"]`);
    (row?.querySelector<HTMLElement>(placeFocus.button ? "button" : "input")
      ?? editor.current?.querySelector<HTMLElement>(".ordered-fields .add"))?.focus();
  }, [placeFocus]);

  function current(includePast = false): MeetingState {
    let monday = "";
    try { monday = weekStart(dayChoices(zone)[0]); } catch { /* Drafts can contain an unfinished timezone. */ }
    return {
      slots: calendarMode ? [] : includePast ? [...slots] : slots.filter(value => !isPastWeekSlot(value, monday)),
      ...(calendarMode ? { calendar_schedule: schedule } : {}),
      timezone: zone,
      places: places.map(({ value }) => value.trim()).filter(Boolean),
      excluded: excluded.split("\n").map(line => line.trim()).filter(Boolean),
      time_weight: values.time_weight,
      reservation: numeric(numbers.reservation),
      max_rounds: numeric(numbers.max_rounds),
      confirm_before_agreeing: values.confirm_before_agreeing,
      private_calendar: values.private_calendar ?? false,
      keep_across_weeks: values.keep_across_weeks ?? false,
      deposit_stars: numeric(numbers.deposit_stars),
    };
  }
  function check() {
    let today: string;
    try { [today] = dayChoices(zone); }
    catch {
      revealDisclosure(advanced.current);
      timezone.current?.focus();
      throw new Error(t("editor.timezone_error"));
    }
    if (calendarMode) {
      if (!calendar.connected) throw new Error(t("calendar.connect_to_publish"));
      if (!validCalendarSchedule(schedule)) {
        editor.current?.querySelector<HTMLInputElement>("#calendar-work-hours input")?.focus();
        throw new Error(t("calendar.work_hours_error"));
      }
    } else {
      const active = current().slots;
      if (!active.length) {
        setAvailabilityFocus({ day: "add" });
        throw new Error(t("common.time_required"));
      }
      const issue = slotIssue(active, zone, saved?.timezone === zone ? saved.slots : []);
      if (issue) {
        const day = active[issue.index]!.split("T")[0]!;
        if (/^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isFinite(Date.parse(day))) {
          setAvailabilityFocus({ day, today });
        } else {
          revealDisclosure(advanced.current);
          revealDisclosure(priorities.current);
          setInvalidIndex(issue.index);
          priorities.current?.querySelectorAll("li")[issue.index]?.querySelector("input")?.focus();
        }
        throw new Error(issue.message);
      }
    }
    const seen = new Set<string>();
    for (const { id, value } of places) {
      const trimmed = value.trim();
      const error = seen.has(trimmed) ? t("editor.duplicate_place") : trimmed ? "" : t("editor.required_place");
      if (error) {
        setInvalid(`place-${id}`);
        setPlaceFocus({ id });
        throw new Error(error);
      }
      seen.add(trimmed);
    }
    for (const id of ["reservation", "rounds", "deposit"]) {
      const input = editor.current?.querySelector<HTMLInputElement>(`#${id}`);
      if (!input || (input.value && input.validity.valid)) continue;
      revealDisclosure(advanced.current);
      revealDisclosure(id === "deposit" ? depositSection.current : custom.current);
      setInvalid(id);
      input.focus();
      throw new Error(t("editor.range_error", { min: input.min, max: input.max }));
    }
  }

  useImperativeHandle(ref, () => ({
    current, check,
    setPreferences(next) {
      setValues(previous => ({
        ...previous,
        confirm_before_agreeing: next.confirm_before_agreeing ?? previous.confirm_before_agreeing,
        private_calendar: next.private_calendar ?? previous.private_calendar ?? false,
        keep_across_weeks: next.keep_across_weeks ?? previous.keep_across_weeks ?? false,
      }));
      if (next.auto_meeting_title !== undefined) setAutoTitle(next.auto_meeting_title);
      setNumbers(previous => {
        const updated = { ...previous };
        for (const [key] of preferenceNumbers) {
          if (next[key] !== undefined) updated[key] = numberText(next[key]);
        }
        return updated;
      });
    },
  }));

  function commitNumber(key: NumberPreference, input: HTMLInputElement) {
    if (input.value === numberText(preferences[key])) return;
    if (key === "confirmation_timeout_minutes") {
      if (input.reportValidity() && Number.isInteger(input.valueAsNumber)) onPreferenceChange({ [key]: input.valueAsNumber });
      return;
    }
    const duration = editor.current?.querySelector<HTMLInputElement>("#default-duration");
    const minimum = editor.current?.querySelector<HTMLInputElement>("#minimum-duration");
    if (!duration || !minimum) return;
    input.setCustomValidity(duration.valueAsNumber < minimum.valueAsNumber ? t("editor.min_duration_error") : "");
    const valid = input.reportValidity();
    input.setCustomValidity("");
    if (valid && [duration, minimum].every(value => value.validity.valid && Number.isInteger(value.valueAsNumber))) {
      onPreferenceChange({ default_duration_minutes: duration.valueAsNumber, minimum_duration_minutes: minimum.valueAsNumber });
    }
  }

  function numberField(key: keyof typeof numbers, id: string, label: string, min: number, max: number, hint?: string, step = "1") {
    const preference = preferenceNumbers.find(([name]) => name === key);
    return <Field key={id} id={id} label={label} {...(hint === undefined ? {} : { hint })}>
      <input id={id} type="number" value={numbers[key]} min={min} max={max} step={step}
        disabled={Boolean(preference && disabled)} aria-invalid={invalid === id ? true : undefined}
        aria-describedby={hint ? `${id}-hint` : undefined}
        onChange={event => { const value = event.currentTarget.value; setNumbers(current => ({ ...current, [key]: value })); changed(); }}
        onBlur={preference ? event => commitNumber(preference[0], event.currentTarget) : undefined} />
    </Field>;
  }

  function preference(key: "confirm_before_agreeing" | "private_calendar" | "keep_across_weeks" | "auto_meeting_title", value: boolean) {
    if (key === "auto_meeting_title") { setAutoTitle(value); changed(); }
    else changeValues({ [key]: value });
    onPreferenceChange({ [key]: value });
  }

  function openTimezone() {
    revealDisclosure(advanced.current);
    timezone.current?.focus();
    timezone.current?.select();
  }
  function changeSchedule(patch: Partial<typeof schedule>) {
    setSchedule(current => ({ ...current, ...patch }));
    changed();
  }
  function changeHour(key: "start_minute" | "end_minute", value: string) {
    const [hours, minutes] = value.split(":").map(Number);
    const minute = value ? hours! * 60 + minutes! : NaN;
    changeSchedule({ [key]: key === "end_minute" && minute === 0 ? 1440 : minute });
  }

  return <div className="meeting-editor" ref={editor}>
    {(calendar.connected || calendarMode) && <Toggle label={t("calendar.source")} hint={t("calendar.source_hint")}
      checked={calendarMode} {...{ disabled }} onChange={enabled => { setCalendarMode(enabled); changed(); }} />}
    {calendarMode ? <section className="availability calendar-work-hours" aria-labelledby="calendar-work-title">
      <div className="section-title">
        <h2 id="calendar-work-title">{t("calendar.work_hours")}</h2>
        <Button className="text-button" onClick={openTimezone}>{zone || t("common.timezone")}</Button>
      </div>
      <div className="preset-row">
        {([["calendar.weekdays", [0, 1, 2, 3, 4]], ["calendar.weekend", [5, 6]],
          ["calendar.every_day", [0, 1, 2, 3, 4, 5, 6]]] as const).map(([label, weekdays]) =>
          <Button className="choice" key={label} aria-pressed={schedule.weekdays.join() === weekdays.join()}
            onClick={() => changeSchedule({ weekdays: [...weekdays] })}>{t(label)}</Button>)}
      </div>
      <fieldset id="calendar-work-hours" className="calendar-work-days" aria-label={t("calendar.work_hours")}>
        {Array.from({ length: 7 }, (_, index) => <label key={index}>
          <span>{weekdayLabel(index)}</span>
          <input type="checkbox" checked={schedule.weekdays.includes(index)} onChange={event => {
            const weekdays = event.currentTarget.checked
              ? [...schedule.weekdays, index].sort((a, b) => a - b)
              : schedule.weekdays.filter(day => day !== index);
            changeSchedule({ weekdays });
          }} />
        </label>)}
      </fieldset>
      <div className="field-grid">
        {([["start_minute", "calendar.work_start"], ["end_minute", "calendar.work_end"]] as const).map(([key, label]) =>
          <Field key={key} id={key} label={t(label)}>
            <input id={key} type="time" step="60" lang={locale} value={Number.isFinite(schedule[key]) ? minuteLabel(schedule[key] % 1440) : ""}
              onChange={event => changeHour(key, event.currentTarget.value)} />
          </Field>)}
      </div>
      <CalendarFreePeriods {...{ calendar, schedule, zone }} />
    </section> : <Availability {...{ slots, zone, saved, calendar, previousSlots }} onChange={changeSlots}
      focus={availabilityFocus} onTimezone={openTimezone} />}
    <div className="editor-settings">
      <div className="ordered-fields">
        <div className="section-title"><h2>{t("common.where")}</h2>
          <Button className="text-button add" aria-label={t("editor.add_place")} onClick={() => {
            const id = sequence.current++;
            changePlaces([...places, { id, value: "" }]);
            setPlaceFocus({ id });
          }}>{t("editor.add")}</Button></div>
        <ol>{places.map(({ value, id }, index) => <li key={id} data-place={id}>
          {places.length > 1 && <div className="row-actions">
            <span className="muted">{t("editor.option_number", { number: index + 1 })}</span>
            {([[-1, "common.move_up", "↑"], [1, "common.move_down", "↓"]] as const).map(([offset, label, glyph]) =>
              places[index + offset] && <Button key={offset} className="icon-button"
                aria-label={t("editor.move_place", { title: t(label), number: index + 1 })} onClick={() => {
                  movePlace(index, offset, true);
                }}>{glyph}</Button>)}
            <Button className="icon-button" aria-label={t("editor.remove_place", { number: index + 1 })} onClick={() => {
              setRemoved({ place: { value, id }, index });
              const next = places.filter(place => place.id !== id);
              changePlaces(next);
              setPlaceFocus({ id: (next[index] ?? next[index - 1])?.id ?? -1 });
            }}>×</Button>
          </div>}
          <input type="text" value={value} placeholder={t("editor.place_hint")}
            aria-keyshortcuts="Alt+ArrowUp Alt+ArrowDown"
            onKeyDown={event => {
              if (!event.altKey || event.shiftKey || event.ctrlKey || event.metaKey) return;
              if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
              event.preventDefault();
              movePlace(index, event.key === "ArrowUp" ? -1 : 1, false);
            }}
            onPaste={event => {
              if (value) return;
              const lines = event.clipboardData.getData("text/plain").split(/\r?\n/).map(line => line.trim()).filter(Boolean);
              if (lines.length < 2) return;
              event.preventDefault();
              const rows = lines.map((text, i) => ({ id: i ? sequence.current++ : id, value: text }));
              const next = [...places];
              next.splice(index, 1, ...rows);
              changePlaces(next);
              setPlaceStatus(t("editor.pasted", { count: rows.length }));
            }}
            aria-label={t("editor.place_number", { number: index + 1 })} aria-invalid={invalid === `place-${id}` ? true : undefined}
            onChange={event => { const text = event.currentTarget.value; changePlaces(places.map(place => place.id === id ? { id, value: text } : place)); }} />
        </li>)}</ol>
        {removed && <div className="undo-row">
          <span role="status">{t("editor.place_removed")}</span>
          <Button className="text-button" onClick={() => {
            const next = [...places];
            next.splice(removed.index, 0, removed.place);
            changePlaces(next);
            setPlaceFocus({ id: removed.place.id });
            setRemoved(undefined);
          }}>{t("editor.place_undo")}</Button>
        </div>}
        <p className="visually-hidden" role="status">{placeStatus}</p>
        {places.length === 1 && !places[0]?.value && <p className="muted priority-hint">{t("editor.paste_places")}</p>}
        <p className="muted priority-hint" hidden={places.length < 2}>{t("editor.priority_hint")}</p>
      </div>
      <section className="rules" aria-labelledby="editor-rules">
        <h2 id="editor-rules">{t("editor.rules")}</h2>
        <Toggle label={t("editor.confirm")} hint={t(values.confirm_before_agreeing ? "editor.confirm_manual" : "editor.confirm_auto")}
          checked={values.confirm_before_agreeing} {...{ disabled }} onChange={value => preference("confirm_before_agreeing", value)} />
        <Toggle label={t("editor.auto_title")} hint={t("editor.auto_title_hint")} checked={autoTitle}
          {...{ disabled }} onChange={value => preference("auto_meeting_title", value)} />
        {!calendarMode && <Toggle label={t("editor.renew_terms")} hint={t(values.keep_across_weeks ? "editor.renew_on" : "editor.renew_off")}
          checked={Boolean(values.keep_across_weeks)} {...{ disabled }} onChange={value => preference("keep_across_weeks", value)} />}
        {preferenceNumbers.map(([key, id, label, max, hint]) => numberField(key, id, t(label), 1, max, hint ? t(hint) : undefined))}
        <Disclosure ref={advanced} title={t("editor.advanced")}>
          <div className="disclosure-content">
            <Field id="timezone" label={t("common.timezone")}>
              <input id="timezone" ref={timezone} value={values.timezone} spellCheck={false} autoCapitalize="none" list="timezones"
                onChange={event => changeValues({ timezone: event.currentTarget.value })} />
            </Field>
            {deviceZone && zone !== deviceZone && <Button className="text-button" onClick={() => {
              changeValues({ timezone: deviceZone }); timezone.current?.focus();
            }}>{t("editor.local_zone", { zone: deviceZone })}</Button>}
            <datalist id="timezones">{zones.map(value => <option key={value} value={value} />)}</datalist>
            <Toggle label={t("editor.private_schedule")} hint={t("editor.private_schedule_hint")} checked={Boolean(values.private_calendar)}
              {...{ disabled }} onChange={value => preference("private_calendar", value)} />
            {!calendarMode && <Priorities details={priorities} {...{ slots, zone, invalidIndex }} onChange={changeSlots} />}
            <Disclosure ref={custom} title={t("editor.preferences")}>
              <div className="disclosure-content">
                <Field id="excluded" label={t("common.excluded_places")} hint={t("editor.excluded_hint")}>
                  <textarea id="excluded" rows={2} value={excluded} aria-describedby="excluded-hint"
                    onChange={event => { setExcluded(event.currentTarget.value); changed(); }} />
                </Field>
                <Field id="weight" label={t("common.time_priority")}>
                  <input id="weight" type="range" min={0} max={100} value={values.time_weight}
                    onChange={event => changeValues({ time_weight: event.currentTarget.valueAsNumber })} />
                </Field>
                <div className="preset-row">
                  {([["editor.by_place", 25], ["editor.balance", 50], ["editor.by_time", 75]] as const).map(([label, weight]) =>
                    <Button key={label} className="choice" aria-pressed={values.time_weight === weight}
                      onClick={() => changeValues({ time_weight: weight })}>{t(label)}</Button>)}
                </div>
                <output htmlFor="weight" className="weighting">{t("editor.weighting", { time: values.time_weight, place: 100 - values.time_weight })}</output>
                <div className="field-grid">
                  {numberField("reservation", "reservation", t("editor.score"), bounds.reservation.min, bounds.reservation.max, t("editor.score_hint"), "any")}
                  {numberField("max_rounds", "rounds", t("editor.rounds"), bounds.maxRounds.min, bounds.maxRounds.max, t("editor.rounds_hint"))}
                </div>
              </div>
            </Disclosure>
            <Disclosure ref={depositSection} title={t("common.deposit")}>
              <div className="disclosure-content">
                {numberField("deposit_stars", "deposit", t("editor.deposit_amount"), bounds.deposit.min, bounds.deposit.max, t("editor.deposit_hint"))}
                <p className="notice">{DEPOSIT_WARNING}</p>
              </div>
            </Disclosure>
          </div>
        </Disclosure>
      </section>
    </div>
    {children}
  </div>;
}
