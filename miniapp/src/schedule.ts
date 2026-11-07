import { zonedIso } from "./mandate";

export function dayChoices(timezone: string, now = new Date()): [string, string] {
  const today = new Intl.DateTimeFormat("sv-SE", {
    timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit",
  }).format(now);
  // Advance the calendar date independently of the length of a local day.
  const tomorrow = new Date(today + "T00:00:00Z");
  tomorrow.setUTCDate(tomorrow.getUTCDate() + 1);
  return [today, tomorrow.toISOString().slice(0, 10)];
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
