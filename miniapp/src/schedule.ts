import { zonedIso } from "./mandate";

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

export function weekStart(day: string): string {
  const weekday = new Date(`${day}T00:00:00Z`).getUTCDay();
  return calendarDay(day, -((weekday + 6) % 7));
}

export function splitSlot(value: string): [string, string] {
  const [day = "", clock = ""] = value.split("T");
  return [day, /^(?:[01]?\d|2[0-3]):[0-5]\d$/.test(clock) ? clock.padStart(5, "0") : ""];
}

export function slotError(value: string, timezone: string, now = Date.now()): string {
  const [day, clock] = splitSlot(value);
  if (!day) return "Выберите дату встречи.";
  if (!clock) return "Выберите время встречи.";
  try {
    const instant = Date.parse(zonedIso(day + "T" + clock, timezone));
    return instant <= now ? "Это время уже прошло. Выберите другое." : "";
  } catch (error) {
    return error instanceof Error ? error.message : "Проверьте время встречи.";
  }
}

export function slotIssue(slots: string[], timezone: string): { index: number; message: string } | undefined {
  const seen = new Set<string>();
  for (const [index, slot] of slots.entries()) {
    const message = seen.has(slot) ? "Это время уже добавлено." : slotError(slot, timezone);
    if (message) return { index, message };
    seen.add(slot);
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
