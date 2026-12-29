import { dateLocale, t } from "./locale";
import type { Meeting } from "./api";
import { calendarDay, dayChoices, weekStart } from "./schedule";

export function day(value: string, timeZone: string): string {
  return new Date(value).toLocaleDateString(dateLocale, {
    timeZone, day: "numeric", month: "short", year: "numeric",
  });
}

export function time(value: string, timeZone: string): string {
  return new Date(value).toLocaleTimeString(dateLocale, { timeZone, hour: "2-digit", minute: "2-digit" });
}

export function meetingTimes(start: string, end: string | null, zone: string): string {
  if (!end) return time(start, zone);
  const date = day(start, zone) === day(end, zone) ? "" : day(end, zone) + " ";
  return `${time(start, zone)} – ${date}${time(end, zone)}`;
}

export type Week = "this" | "next" | "all";

export function filterMeetings(events: Meeting[], zone: string, week: Week, now = new Date()): Meeting[] {
  if (week === "all") return events;
  const monday = weekStart(dayChoices(zone, now)[0]);
  const start = week === "next" ? calendarDay(monday, 7) : monday;
  const end = calendarDay(start, 7);
  return events.filter(event => {
    const date = dayChoices(zone, new Date(event.start))[0];
    return date >= start && date < end;
  });
}

export function dateLabel(start: string, zone: string, now: Date): [string, string] {
  const date = new Date(start);
  const [today, tomorrow] = dayChoices(zone, now);
  const [key] = dayChoices(zone, date);
  const label = key === today ? t("meetings.today") : key === tomorrow ? t("meetings.tomorrow")
    : date.toLocaleDateString(dateLocale, { timeZone: zone, weekday: "long" });
  return [label.charAt(0).toUpperCase() + label.slice(1),
    date.toLocaleDateString(dateLocale, { timeZone: zone, day: "numeric", month: "long" })];
}
