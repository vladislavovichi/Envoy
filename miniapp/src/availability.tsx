import { useLayoutEffect, useRef, useState, type FormEvent, type PointerEvent, type Ref } from "react";
import { dateLocale, locale, t } from "./locale";
import { Button, Disclosure, Field, Icon, Modal, revealDisclosure } from "./ui";
import { zonedIso, type MeetingState } from "./mandate";
import type { CalendarStatus } from "./api";
import { calendarDay, copyWeekSlots, dayChoices, durationEnd, elapsedMinutes, isPastWeekSlot, replaceDaySlots, slotIssue, slotLabel, splitSlot, weekStart } from "./schedule";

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

export function normalizeSlots(initial: string[]) {
  return initial.filter(Boolean).map(value => {
    const [day, start, end] = splitSlot(value);
    const finish = value.split("/")[1];
    return end ? `${day}T${start}/${finish?.includes("T") ? finish : end}` : `${day}T${start}`;
  });
}

const weekOffset = (day: string, today: string) =>
  (date(weekStart(day)).getTime() - date(weekStart(today)).getTime()) / (7 * 86400000);

export type AvailabilityFocus = { day: string; today: string } | { day: "add" };
type ScheduleProps = { slots: string[]; zone: string; onChange: (slots: string[]) => void };
type DaySelection = { day: string; trigger: HTMLButtonElement };

export function Availability({ slots, zone, onChange, saved, previousSlots, calendar, focus, onTimezone }:
  ScheduleProps & {
    saved: MeetingState | null; previousSlots: string[]; calendar: CalendarStatus;
    focus: AvailabilityFocus | undefined; onTimezone: () => void;
  }) {
  let today = "";
  try { [today] = dayChoices(zone); } catch { /* The timezone field reports invalid entries. */ }
  const monday = today ? weekStart(today) : "";
  const [offset, setOffset] = useState(() => {
    const firstFuture = saved && saved.timezone === zone && today && slots.map(dateKey).filter(day => day >= today).sort()[0];
    return firstFuture ? weekOffset(firstFuture, today) : 0;
  });
  const [copied, setCopied] = useState<{ before: string[]; after: string[] }>();
  const [selected, setSelected] = useState("");
  const [sheet, setSheet] = useState<DaySelection>();
  const [sheetOpen, setSheetOpen] = useState(false);
  const [focusDay, setFocusDay] = useState("");
  const viewport = useRef<HTMLDivElement>(null);
  const track = useRef<HTMLDivElement>(null);
  const strip = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const add = useRef<HTMLButtonElement>(null);
  const previousArrow = useRef<HTMLButtonElement>(null);
  const nextArrow = useRef<HTMLButtonElement>(null);
  const pendingSlide = useRef(0);
  const swipe = useRef<{ id: number; x: number; y: number; start: number; origin?: number }>(undefined);
  const suppressTap = useRef(false);
  const applied = useRef(false);
  const priorZone = useRef(zone);
  const displayedWeek = today ? calendarDay(monday, offset * 7) : "";
  const days = today ? Array.from({ length: 7 }, (_, index) => calendarDay(displayedWeek, index)) : [];
  const previousMonday = today ? calendarDay(monday, -7) : "";
  const history = [...new Map([...previousSlots, ...slots].map(value => [value.split("/")[0], value])).values()]
    .filter(value => dateKey(value) >= previousMonday && dateKey(value) < monday);
  const addDay = days.find(day => day >= today && !slots.some(value => dateKey(value) === day))
    ?? days.find(day => day >= today);
  const last = days[6];
  const formatter = displayedWeek.slice(0, 4) === last?.slice(0, 4) ? rangeFormat : shortDate;
  const busyTime = today ? new Intl.DateTimeFormat(dateLocale, { timeZone: zone, hour: "2-digit", minute: "2-digit" }) : null;
  const busyDay = today ? new Intl.DateTimeFormat("sv-SE", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" }) : null;
  const currentWeek = offset === -1 && today ? copyWeekSlots(history, 7, zone, Date.now()) : [];
  const target = currentWeek.length ? 0 : 1;
  const candidates = target === 0 ? currentWeek : offset === -1 && today ? copyWeekSlots(history, 14, zone, Date.now()) : [];
  const starts = new Set(slots.map(value => value.split("/")[0]));
  const additions = candidates.filter(value => !starts.has(value.split("/")[0]));

  function dayCell(day: string) {
    return strip.current?.querySelector<HTMLButtonElement>(`[data-day="${day}"]:not(:disabled)`);
  }
  useLayoutEffect(() => {
    if (priorZone.current === zone) return;
    priorZone.current = zone;
    setOffset(0);
    setSelected("");
  }, [zone]);
  useLayoutEffect(() => {
    if (!focus) return;
    const hasDate = "today" in focus;
    setOffset(hasDate ? weekOffset(focus.day, focus.today) : 0);
    if (hasDate) setSelected(focus.day);
    setFocusDay(focus.day);
  }, [focus]);
  useLayoutEffect(() => {
    if (!focusDay) return;
    (focusDay === "add" ? add.current : dayCell(focusDay))?.focus();
    setFocusDay("");
  }, [focusDay]);

  useLayoutEffect(() => {
    const week = track.current;
    if (!week) return;
    settleWeek(week, pendingSlide.current);
    pendingSlide.current = 0;
  }, [displayedWeek, zone]);

  function slidePosition(week: HTMLElement) {
    const transform = getComputedStyle(week).transform;
    return transform === "none" ? 0 : new DOMMatrix(transform).m41;
  }
  function dragWeek(week: HTMLElement, position: number) {
    week.classList.remove("week-settling");
    week.style.setProperty("--week-drag", `${position}px`);
  }
  function settleWeek(week: HTMLElement, from: number) {
    dragWeek(week, from);
    // Apply the release position before starting the transition to zero.
    if (from && slidePosition(week)) week.classList.add("week-settling");
    week.style.removeProperty("--week-drag");
  }
  function moveWeek(direction: number) {
    swipe.current = undefined;
    const week = track.current;
    if (week) {
      const width = week.getBoundingClientRect().width;
      // Rebase the visible panes around the newly selected week.
      pendingSlide.current = Math.max(-width, Math.min(width, slidePosition(week) + direction * width));
    }
    if (strip.current?.contains(document.activeElement)) {
      (direction < 0 ? previousArrow : nextArrow).current?.focus({ preventScroll: true });
    }
    setOffset(value => value + direction);
    setSelected("");
  }
  function pointerDown(event: PointerEvent<HTMLDivElement>) {
    if (!event.isPrimary) return;
    suppressTap.current = false;
    if (event.pointerType === "touch" && days.length) {
      swipe.current = { id: event.pointerId, x: event.clientX, y: event.clientY, start: event.timeStamp };
    }
  }
  function pointerMove(event: PointerEvent<HTMLDivElement>) {
    const gesture = swipe.current;
    const week = track.current;
    if (gesture?.id !== event.pointerId || !week) return;
    const dx = event.clientX - gesture.x;
    const dy = event.clientY - gesture.y;
    if (gesture.origin === undefined) {
      if (Math.abs(dy) > 8 && Math.abs(dy) >= Math.abs(dx)) swipe.current = undefined;
      if (!swipe.current || Math.abs(dx) <= 8) return;
      gesture.origin = slidePosition(week);
      suppressTap.current = true;
      event.currentTarget.setPointerCapture(event.pointerId);
    }
    const width = week.getBoundingClientRect().width;
    dragWeek(week, Math.max(-width, Math.min(width, gesture.origin + dx)));
  }
  function finishSwipe(event: PointerEvent<HTMLDivElement>) {
    const gesture = swipe.current;
    if (gesture?.id !== event.pointerId) return;
    swipe.current = undefined;
    if (gesture.origin === undefined) return;
    const dx = event.clientX - gesture.x;
    const distance = Math.abs(dx);
    if (event.type === "pointerup" && (distance >= 40 || (distance >= 20 && event.timeStamp - gesture.start < 180))) {
      moveWeek(dx < 0 ? 1 : -1);
    } else if (track.current) {
      settleWeek(track.current, slidePosition(track.current));
    }
  }
  function open(day: string, trigger: HTMLButtonElement) {
    applied.current = false;
    setSelected(day);
    setSheet({ day, trigger });
    setSheetOpen(true);
  }
  function blocked(value: string, day: string) {
    if (offset < 0 || !calendar.connected || !calendar.busy_intervals?.length) return false;
    const [, start, end] = splitSlot(value);
    try {
      const begins = Date.parse(zonedIso(`${day}T${start}`, zone));
      const finish = value.split("/")[1];
      const ends = end ? Date.parse(zonedIso(finish?.includes("T") ? finish : `${day}T${end}`, zone)) : begins + 1000;
      return calendar.busy_intervals.some(([from, to]) => calendar.complete
        ? begins < Date.parse(to) && ends > Date.parse(from)
        : begins === Date.parse(from) && ends === Date.parse(to));
    } catch { return false; }
  }
  function busyHours(day: string) {
    if (offset < 0 || !calendar.connected || !calendar.complete || !busyTime || !busyDay) return [];
    return calendar.busy_intervals?.flatMap(([start, end]) => {
      const begins = Date.parse(start);
      const ends = Date.parse(end);
      const first = busyDay.format(begins);
      if (day < first || day > busyDay.format(ends - 1)) return [];
      const from = day === first ? busyTime.format(begins) : "00:00";
      const to = day === busyDay.format(ends) ? busyTime.format(ends) : "24:00";
      return [`${from}–${to}`];
    }) ?? [];
  }
  function weekSchedule(weekOffset: number) {
    const values = weekOffset === -1 ? history : slots;
    return days.map((_, index) => {
      const day = calendarDay(monday, weekOffset * 7 + index);
      return { day, values: values.filter(value => dateKey(value) === day && slotLabel(value)) };
    });
  }
  const schedule = weekSchedule(offset);
  function renderWeek(relative: -1 | 0 | 1) {
    const preview = relative !== 0;
    const week = offset + relative;
    return <div key={relative} className="week-strip" ref={preview ? undefined : strip}
      data-preview={preview ? relative : undefined} aria-hidden={preview || undefined} inert={preview}>
      {(preview ? weekSchedule(week) : schedule).map(({ day, values }) => {
        const label = capitalize(fullDay.format(date(day)));
        const disabled = week < 0 || (day < today && !values.length);
        return <Button key={day} className="week-day" data-day={preview ? undefined : day}
          aria-label={values.length ? t("availability.date_options", { date: label, count: values.length }) : label}
          aria-pressed={!preview && selected === day} aria-current={day === today ? "date" : undefined}
          disabled={disabled} aria-haspopup={disabled || preview ? undefined : "dialog"}
          onKeyDown={event => {
            if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
            const delta = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1
              : event.key === "PageDown" ? 7 : event.key === "PageUp" ? -7 : 0;
            if (!delta) return;
            event.preventDefault();
            const next = calendarDay(day, delta);
            if (next < today && !dayCell(next)) return;
            setOffset(weekOffset(next, today));
            setFocusDay(next);
          }}
          onClick={preview ? undefined : event => open(day, event.currentTarget)}>
          <span>{capitalize(weekday.format(date(day)))}</span><strong>{date(day).getUTCDate()}</strong>
          <span className="week-dots" aria-hidden="true">{values.map((_, index) => <span key={index} />)}</span>
        </Button>;
      })}
    </div>;
  }

  return <section className="availability" aria-labelledby="availability-title">
    <div className="section-title week-heading">
      <h2 id="availability-title">{t("availability.title")}</h2>
      {today && <Button className="text-button" onClick={() => {
        setOffset(0); setFocusDay(today); setSelected(today);
      }}>{t("availability.today")}</Button>}
    </div>
    <div className="week-nav">
      <Button ref={previousArrow} className="week-arrow week-arrow-prev" aria-label={t("availability.previous_week")} onClick={() => moveWeek(-1)} />
      <p aria-live="polite" aria-atomic="true">{last && formatter.formatRange(date(displayedWeek), date(last))}</p>
      <Button ref={nextArrow} className="week-arrow week-arrow-next" aria-label={t("availability.next_week")} onClick={() => moveWeek(1)} />
    </div>
    <div className="week-viewport" ref={viewport} onPointerDown={pointerDown} onPointerMove={pointerMove}
      onPointerUp={finishSwipe} onPointerCancel={finishSwipe}
      onLostPointerCapture={event => { if (event.target === viewport.current) finishSwipe(event); }}
      onClickCapture={event => { if (suppressTap.current && event.detail) { event.preventDefault(); event.stopPropagation(); } }}>
      <div className="week-track" ref={track}>{renderWeek(-1)}{renderWeek(0)}{renderWeek(1)}</div>
    </div>
    <div className="availability-header">
      <h3>{!today ? t("availability.schedule") : offset === 0 ? t("availability.this_week")
        : offset === -1 ? t("availability.last_week") : t("availability.week")}</h3>
      <Button className="zone-button" onClick={onTimezone} aria-label={today ? t("availability.change_timezone", { timezone: zoneName(zone) }) : undefined}>
        {today ? zoneName(zone) : t("availability.select_timezone")}
      </Button>
    </div>
    <div className="availability-list" ref={list}>{schedule.map(({ day, values }) => {
      const label = capitalize(shortDay.format(date(day)));
      const row = <><span>{label}</span><span className="time-chips">{values.map((value, index) => {
        const conflict = blocked(value, day);
        return <span key={index} className={conflict ? "calendar-conflict" : undefined}>
          {slotLabel(value)}{conflict && <small>{t("calendar.conflict")}</small>}
        </span>;
      })}</span></>;
      return <DayRows key={day} row={values.length ? offset < 0
        ? <div className="availability-row past">{row}</div>
        : <Button className="availability-row" data-day={day} aria-haspopup="dialog" onClick={event => open(day, event.currentTarget)}>
          {row}<span className="row-chevron" aria-hidden="true" />
        </Button> : null} busy={busyHours(day)} label={label} />;
    })}</div>
    <Button ref={add} className="text-button add availability-add" hidden={!addDay}
      onClick={event => { if (addDay) open(addDay, event.currentTarget); }}>{t("availability.add_time")}</Button>
    <div className="previous-schedule" hidden={offset !== -1 || !history.some(value => slotLabel(value))}>
      <p className="muted">{t("availability.previous_filled")}</p>
      <Button className="secondary week-copy" disabled={!additions.length} onClick={() => {
        const after = [...slots, ...additions];
        setCopied({ before: slots, after });
        onChange(after);
        setOffset(target);
        setSelected(dateKey(additions[0]!));
        setFocusDay(dateKey(additions[0]!));
      }}><Icon name="calendar" size={18} />{t(target === 0 ? "availability.copy_this_week" : "availability.copy_next_week")}</Button>
    </div>
    {copied && slots === copied.after && <div className="undo-row">
      <span role="status">{t("availability.copied", { count: slots.length - copied.before.length })}</span>
      <Button className="text-button" onClick={() => {
        onChange(copied.before); setCopied(undefined); setSelected(""); setOffset(-1);
        previousArrow.current?.focus();
      }}>{t("availability.copy_undo")}</Button>
    </div>}
    <Modal className="day-sheet" aria-labelledby="day-sheet-title" aria-describedby="day-sheet-zone"
      open={sheetOpen} focus="#day-sheet-title" onClick={event => {
        if (event.target === event.currentTarget) setSheetOpen(false);
      }} onClose={() => {
        if (!sheet) return;
        setSheetOpen(false);
        setSheet(undefined);
        const cell = dayCell(sheet.day);
        const row = list.current?.querySelector<HTMLButtonElement>(`[data-day="${sheet.day}"]`);
        const target = sheet.trigger === add.current ? add.current : sheet.trigger.classList.contains("availability-row") ? row : cell;
        (applied.current ? (target && !target.hidden ? target : cell ?? previousArrow.current) : sheet.trigger)
          ?.focus({ preventScroll: true });
      }}>
      {sheet && <DaySheet day={sheet.day} zone={zone} slots={slots} retained={saved?.timezone === zone ? saved.slots : []}
        onApply={values => { applied.current = true; onChange(values); }} onClose={() => setSheetOpen(false)} />}
    </Modal>
  </section>;
}

function DayRows({ row, busy, label }: { row: React.ReactNode; busy: string[]; label: string }) {
  return <>{row}{busy.length > 0 && <div className="availability-row calendar-busy-row">
    <span>{label}<small>{t("calendar.busy_day")}</small></span>
    <span className="time-chips">{busy.map((clock, index) => <span key={index} className="calendar-conflict">{clock}</span>)}</span>
  </div>}</>;
}

type TimeEntry = { id: number; index?: number; start: string; end: string; overnight: boolean };

function DayGrip({ onClose }: { onClose: () => void }) {
  const grip = useRef<HTMLDivElement>(null);
  const drag = useRef<{ id: number; x: number; y: number } | null>(null);

  useLayoutEffect(() => {
    const sheet = grip.current!.closest("dialog")!;
    return () => { sheet.style.removeProperty("--day-pull"); };
  }, []);

  async function finish(event: PointerEvent<HTMLDivElement>) {
    const start = drag.current;
    if (!start || start.id !== event.pointerId) return;
    drag.current = null;
    const handle = event.currentTarget;
    const sheet = handle.closest("dialog")!;
    const distance = event.clientY - start.y;
    const dismiss = event.type === "pointerup" && distance >= Math.min(120, sheet.offsetHeight * .3)
      && distance > Math.abs(event.clientX - start.x) && handle.offsetWidth > 0;
    delete handle.dataset.dragging;
    sheet.style.removeProperty("--day-pull");
    if (!dismiss) return;

    handle.dataset.closing = "";
    handle.closest("form")!.inert = true;
    await Promise.allSettled(sheet.getAnimations().map(animation => animation.finished));
    if (handle.isConnected && sheet.open) onClose();
  }

  return <div ref={grip} className="day-grip" aria-hidden="true"
    onPointerDown={event => {
      if (!event.isPrimary || event.button !== 0 || drag.current) return;
      event.currentTarget.setPointerCapture(event.pointerId);
      drag.current = { id: event.pointerId, x: event.clientX, y: event.clientY };
    }}
    onPointerMove={event => {
      const start = drag.current;
      if (!start || start.id !== event.pointerId) return;
      const dy = Math.max(0, event.clientY - start.y);
      event.currentTarget.dataset.dragging = "";
      event.currentTarget.closest("dialog")!.style.setProperty("--day-pull", dy + "px");
    }}
    onPointerUp={finish} onPointerCancel={finish} onLostPointerCapture={finish} />;
}

function DaySheet({ day, zone, slots, retained, onApply, onClose }: {
  day: string; zone: string; slots: string[]; retained: string[]; onApply: (value: string[]) => void; onClose: () => void;
}) {
  const [original] = useState(() => slots.flatMap((value, index) => dateKey(value) === day ? [index] : []));
  const [entries, setEntries] = useState<TimeEntry[]>(() => original.length ? original.map((index, position) => {
    const value = slots[index]!;
    const [, start, end] = splitSlot(value);
    return { id: position + 1, index, start, end, overnight: value.split("/")[1]?.includes("T") ?? false };
  }) : [{ id: 1, start: "", end: "", overnight: false }]);
  const [removed, setRemoved] = useState<{ entry: TimeEntry; index: number }>();
  const sequence = useRef(entries.length);
  const [error, setError] = useState("");
  const [invalid, setInvalid] = useState("");
  const [focus, setFocus] = useState("");
  const form = useRef<HTMLFormElement>(null);
  useLayoutEffect(() => {
    if (focus) form.current?.querySelector<HTMLElement>(focus)?.focus();
    setFocus("");
  }, [focus]);
  const more = ".day-more";

  function update(id: number, patch: Partial<TimeEntry>) {
    setEntries(current => current.map(entry => entry.id === id ? { ...entry, ...patch } : entry));
    setError("");
    setInvalid("");
  }
  function apply(event: FormEvent) {
    event.preventDefault();
    const values = entries.map(({ index, start, end, overnight }) => {
      const previous = index === undefined ? undefined : slots[index];
      const previousFinish = previous?.split("/")[1];
      const finishDay = previousFinish?.includes("T") ? previousFinish.slice(0, 10) : calendarDay(day, 1);
      const finish = overnight && end ? `${finishDay}T${end}` : end;
      const beginning = `${day}T${start}`;
      return !finish && !overnight && previous && !previousFinish ? beginning : `${beginning}/${finish}`;
    });
    const issue = slotIssue(values, zone, retained);
    if (issue || (!original.length && !values.length)) {
      const entry = issue && entries[issue.index];
      const input = entry ? `day-${entry.start && (!entry.end || (!entry.overnight && entry.end <= entry.start)) ? "end" : "clock"}-${entry.id}` : "";
      setError(issue?.message ?? t("common.time_required"));
      setInvalid(input);
      setFocus(input ? `#${input}` : more);
      return;
    }
    onApply(replaceDaySlots(slots, original, entries.map(({ index }, position) => ({ index, value: values[position]! }))));
    onClose();
  }

  return <form className="day-form" noValidate onSubmit={apply} ref={form}>
      <div className="day-sheet-body">
        <DayGrip onClose={onClose} />
        <h2 id="day-sheet-title" tabIndex={-1}>{capitalize(fullDay.format(date(day)))}</h2>
        <Button className="icon-button day-close" aria-label={t("common.close")} onClick={onClose}>×</Button>
        <p className="muted" id="day-sheet-zone">{zoneName(zone)}</p>
        <div className={original.length ? "day-fields" : "day-fields day-fields-new"}>{entries.map((entry, index) =>
          <div className="day-time" key={entry.id}>
            {([["clock", "start", "availability.start"], ["end", "end", "availability.end"]] as const).map(([prefix, key, label]) => {
              const id = `day-${prefix}-${entry.id}`;
              return <Field key={key} id={id} label={t(label)}>
                <input id={id} type="time" step="60" lang={locale} value={entry[key]}
                  aria-invalid={invalid === id ? true : undefined}
                  aria-describedby={invalid === id ? "day-error" : undefined}
                  onChange={event => update(entry.id, { [key]: event.currentTarget.value })} />
              </Field>;
            })}
            <div className="day-time-actions">
              <label className="day-overnight"><input type="checkbox" id={`day-overnight-${entry.id}`} checked={entry.overnight}
                onChange={event => update(entry.id, { overnight: event.currentTarget.checked })} />{t("availability.overnight")}</label>
              <Button className="icon-button" aria-label={t("availability.remove_time", { sequence: entry.id })} onClick={() => {
                const remaining = entries.filter(value => value.id !== entry.id);
                const next = remaining[index] ?? remaining[index - 1];
                setRemoved({ entry, index });
                setEntries(remaining);
                setError("");
                setInvalid("");
                setFocus(next ? `#day-clock-${next.id}` : more);
              }}>×</Button>
            </div>
            <DurationChoices day={day} zone={zone} entry={entry} onChange={patch => update(entry.id, patch)} />
          </div>)}</div>
        {removed && <div className="undo-row">
          <span role="status">{t("availability.removed")}</span>
          <Button className="text-button" onClick={() => {
            const restored = [...entries];
            restored.splice(removed.index, 0, removed.entry);
            setEntries(restored);
            setFocus(`#day-clock-${removed.entry.id}`);
            setRemoved(undefined); setInvalid(""); setError("");
          }}>{t("availability.undo")}</Button>
        </div>}
        <Button className="text-button add day-more" onClick={() => {
          const id = ++sequence.current;
          setEntries(current => [...current, { id, start: "", end: "", overnight: false }]);
          setFocus(`#day-clock-${id}`);
        }}>{t("availability.add_more")}</Button>
        <p className="feedback error" role="alert" id="day-error">{error}</p>
      </div>
      <div className="day-sheet-footer"><Button type="submit" className="primary">
        {t(original.length ? "availability.done" : "availability.add_time")}
      </Button></div>
    </form>;
}

function DurationChoices({ day, zone, entry, onChange }: {
  day: string; zone: string; entry: TimeEntry; onChange: (patch: Partial<TimeEntry>) => void;
}) {
  const { start, end, overnight } = entry;
  const duration = elapsedMinutes(day, start, end, overnight, zone);
  return <div className="duration-choices" role="group" aria-label={t("availability.duration")}>
    {[30, 60, 90].map(minutes => {
      const finish = durationEnd(day, start, minutes, zone);
      return <Button key={minutes} className="choice" disabled={!finish} aria-pressed={duration === minutes}
        aria-label={t("availability.pick", { minutes })} onClick={() => finish && onChange(finish)}>
        {t("availability.minutes", { minutes })}
      </Button>;
    })}
    {duration && ![30, 60, 90].includes(duration) &&
      <span className="muted">{t("availability.minutes", { minutes: duration })}</span>}
  </div>;
}

export function Priorities({ slots, zone, onChange, details, invalidIndex }: ScheduleProps & {
  details: Ref<HTMLDetailsElement>; invalidIndex: number | undefined;
}) {
  const list = useRef<HTMLOListElement>(null);
  const [focus, setFocus] = useState<{ rank: number; direction?: -1 | 1 }>();
  const [move, setMove] = useState({ sequence: 0, rank: -1, message: "" });
  let monday = "";
  try { monday = weekStart(dayChoices(zone)[0]); } catch { /* Preserve legacy entries while editing the timezone. */ }
  const indices = slots.flatMap((slot, index) => isPastWeekSlot(slot, monday) ? [] : [index]);
  const hidden = indices.length < 2 && indices.every(index => dateKey(slots[index]!));
  useLayoutEffect(() => {
    if (focus === undefined) return;
    const section = list.current?.closest("details");
    if (focus.rank < 0) (hidden ? section?.closest(".rules") : section)?.querySelector("summary")?.focus();
    else {
      const row = list.current?.children[focus.rank];
      const sameDirection = row?.querySelector<HTMLButtonElement>(`button[data-direction="${focus.direction}"]:enabled`);
      (sameDirection ?? row?.querySelector<HTMLButtonElement>("button:not(:disabled)"))?.focus();
    }
    setFocus(undefined);
  }, [focus, hidden]);
  useLayoutEffect(() => {
    if (invalidIndex === undefined) return;
    const input = list.current?.children[invalidIndex]?.querySelector("input");
    const section = list.current?.closest("details");
    revealDisclosure(section?.parentElement?.closest("details"));
    revealDisclosure(section);
    input?.focus();
  }, [invalidIndex]);

  return <Disclosure ref={details} title={t("common.time_priority")} hidden={hidden}>
    <p className="muted">{t("availability.priority_hint")}</p>
    <ol className="priority-list" ref={list}>{indices.map((index, rank) => {
      const value = slots[index]!;
      const day = dateKey(value);
      const clock = slotLabel(value);
      const id = `legacy-day-${index}`;
      return <li key={index}>
        {day ? <span>{`${shortDate.format(date(day))} · ${clock || t("availability.enter_time")}`}</span>
          : <Field id={id} label={clock ? t("availability.date_for", { clock }) : t("availability.option_date")}>
            <input id={id} type="date" onChange={event => {
              onChange(slots.map((slot, position) => position === index
                ? `${event.currentTarget.value}T${value.slice(value.indexOf("T") + 1)}` : slot));
              setFocus({ rank });
            }} />
          </Field>}
        <div className="row-actions">
          {([[-1, "common.move_up", "↑"], [1, "common.move_down", "↓"]] as const).map(([direction, label, glyph]) => {
            const destination = indices[rank + direction];
            return <Button key={direction} className="icon-button" data-direction={direction} disabled={destination === undefined}
              aria-label={t("availability.move_option", { label: t(label), number: rank + 1 })} onClick={() => {
                if (destination === undefined) return;
                const reordered = [...slots];
                reordered.splice(index, 1);
                reordered.splice(destination, 0, value);
                onChange(reordered);
                const nextRank = rank + direction;
                setFocus({ rank: nextRank, direction });
                setMove(current => ({
                  sequence: current.sequence + 1,
                  rank: nextRank,
                  message: t("availability.priority_moved", { number: nextRank + 1, total: indices.length }),
                }));
              }}>{glyph}</Button>;
          })}
          {!day && <Button className="icon-button" aria-label={t("availability.remove_option", { number: rank + 1 })}
            onClick={() => { onChange(slots.filter((_, position) => position !== index)); setFocus({ rank: -1 }); }}>×</Button>}
        </div>
        {move.rank === rank && <span key={move.sequence} className="priority-settlement" aria-hidden="true" />}
      </li>;
    })}</ol>
    <span className="visually-hidden" role="status"><span key={move.sequence}>{move.message}</span></span>
  </Disclosure>;
}
