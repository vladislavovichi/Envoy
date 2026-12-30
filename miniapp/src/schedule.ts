import { dateLocale, t } from "./locale";
import { zonedIso, type CalendarSchedule } from "./mandate";

export function dayChoices(timezone: string, now = new Date()): [string, string] {
  const today = new Intl.DateTimeFormat("sv-SE", {
    timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit",
  }).format(now);
  return [today, calendarDay(today, 1)];
}

export function calendarDay(day: string, offset: number): string {
  const date = new Date(`${day}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + offset);
  return date.toISOString().slice(0, 10);
}

export function minuteLabel(minute: number): string {
  return `${String(Math.floor(minute / 60)).padStart(2, "0")}:${String(minute % 60).padStart(2, "0")}`;
}

const weekdayFormat = new Intl.DateTimeFormat(dateLocale, { weekday: "short", timeZone: "UTC" });
export function weekdayLabel(index: number): string {
  return weekdayFormat.format(Date.UTC(2026, 11, 21 + index));
}

export function calendarFreePeriods(
  schedule: CalendarSchedule,
  timezone: string,
  occupied: [string, string][],
  now = new Date(),
): [number, number][] {
  const [today] = dayChoices(timezone, now);
  const earliest = Math.floor(now.getTime() / 60000) * 60000 + 60000;
  const busy = occupied.map(([start, end]) => [Date.parse(start), Date.parse(end)] as const)
    .filter(([start, end]) => Number.isFinite(start) && end > start)
    .sort(([left], [right]) => left - right);
  const free: [number, number][] = [];
  function at(day: string, minute: number): number {
    try {
      return Date.parse(zonedIso(`${minute === 1440 ? calendarDay(day, 1) : day}T${minuteLabel(minute % 1440)}`, timezone, true));
    } catch { return NaN; }
  }
  for (let offset = 0; offset < 7; offset++) {
    const day = calendarDay(today, offset);
    if (!schedule.weekdays.includes((new Date(`${day}T00:00:00Z`).getUTCDay() + 6) % 7)) continue;
    let cursor = Math.max(earliest, at(day, schedule.start_minute));
    const end = at(day, schedule.end_minute);
    if (!(cursor < end)) continue;
    for (const [begins, finishes] of busy) {
      if (finishes <= cursor) continue;
      if (begins >= end) break;
      if (cursor < begins) free.push([cursor, begins]);
      cursor = Math.max(cursor, finishes);
    }
    if (cursor < end) free.push([cursor, end]);
  }
  return free;
}

export function weekStart(day: string): string {
  const weekday = new Date(`${day}T00:00:00Z`).getUTCDay();
  return calendarDay(day, -((weekday + 6) % 7));
}

function isCalendarDay(day: string): boolean {
  return /^\d{4}-\d{2}-\d{2}$/.test(day)
    && new Date(`${day}T00:00:00Z`).toJSON()?.slice(0, 10) === day;
}

export function isPastWeekSlot(value: string, monday: string): boolean {
  const [day] = splitSlot(value);
  return day < monday && isCalendarDay(day);
}

export function copyWeekSlots(slots: string[], days: number, timezone: string, now: number): string[] {
  const shift = (value: string) => calendarDay(value.slice(0, 10), days) + value.slice(10);
  return slots.flatMap(value => {
    const [start = "", end] = value.split("/");
    if (!isCalendarDay(start.slice(0, 10))) return [];
    if (end?.includes("T")
      && (!isCalendarDay(end.slice(0, 10)) || !Number.isFinite(Date.parse(end + "Z")))) return [];
    const copy = shift(start) + (end === undefined ? "" : "/" + (end.includes("T") ? shift(end) : end));
    return slotError(copy, timezone, now) ? [] : [copy];
  });
}

export function splitSlot(value: string): [string, string, string] {
  const [start = "", end = ""] = value.split("/");
  const [day = "", clock = ""] = start.split("T");
  const normalize = (raw: string) => /^(?:[01]?\d|2[0-3]):[0-5]\d$/.test(raw) ? raw.padStart(5, "0") : "";
  return [day, normalize(clock), normalize(end.split("T").at(-1) ?? "")];
}

export function slotLabel(value: string): string {
  const [, start, end] = splitSlot(value);
  const followingDay = value.split("/")[1]?.includes("T");
  return end ? `${start}–${end}${followingDay ? t("schedule.following_day") : ""}` : start;
}

export function slotError(value: string, timezone: string, now = Date.now()): string {
  const [day, clock, end] = splitSlot(value);
  if (!day) return t("schedule.date_required");
  if (!clock) return t("schedule.time_required");
  try {
    const instant = Date.parse(zonedIso(day + "T" + clock, timezone));
    if (instant <= now) return t("schedule.past");
    if (value.includes("/") && !end) return t("schedule.end_required");
    const finish = value.split("/")[1];
    if (end && Date.parse(zonedIso(finish?.includes("T") ? finish : day + "T" + end, timezone)) <= instant) {
      return t("common.end_after_start");
    }
    return "";
  } catch (error) {
    return error instanceof Error ? error.message : t("schedule.invalid_time");
  }
}

export function slotIssue(slots: string[], timezone: string, retained: string[] = []): { index: number; message: string } | undefined {
  const seen = new Set<string>();
  for (const [index, slot] of slots.entries()) {
    const start = slot.split("/")[0]!;
    const message = seen.has(start) ? t("schedule.duplicate_start") : retained.includes(slot) ? "" : slotError(slot, timezone);
    if (message) return { index, message };
    seen.add(start);
  }
}

export function replaceDaySlots(
  slots: string[],
  original: number[],
  entries: { index: number | undefined; value: string }[],
): string[] {
  const dayIndices = new Set(original);
  const updated = new Map(entries.map(({ index, value }) => [index, value]));
  return [
    ...slots.flatMap((slot, index) => dayIndices.has(index) ? updated.get(index) ?? [] : slot),
    ...entries.filter(({ index }) => index === undefined).map(({ value }) => value),
  ];
}

// A duration is elapsed time, even if the local clock jumps while the meeting is in progress.
export function durationEnd(day: string, start: string, minutes: number, zone: string) {
  if (!start) return;
  try {
    const instant = Date.parse(zonedIso(day + "T" + start, zone)) + minutes * 60000;
    const finish = new Date(instant);
    const end = finish.toLocaleTimeString("en-GB", { timeZone: zone, hour: "2-digit", minute: "2-digit" });
    const [endDay] = dayChoices(zone, finish);
    if (Date.parse(zonedIso(endDay + "T" + end, zone)) !== instant) return;
    return { end, overnight: endDay !== day };
  } catch { return; }
}

export function elapsedMinutes(day: string, start: string, end: string, overnight: boolean, zone: string) {
  if (!start || !end) return;
  try {
    const from = Date.parse(zonedIso(day + "T" + start, zone));
    const to = Date.parse(zonedIso((overnight ? calendarDay(day, 1) : day) + "T" + end, zone));
    if (to > from) return (to - from) / 60000;
  } catch { /* Leave incomplete or invalid times to slot validation. */ }
}
