import { describe, expect, it } from "vitest";
import { dayChoices, slotError, splitSlot } from "../src/schedule";

describe("time editor", () => {
  it("uses the meeting timezone at midnight and across New Year", () => {
    const now = new Date("2026-12-31T22:00:00Z");
    expect(dayChoices("Europe/Moscow", now)).toEqual(["2027-01-01", "2027-01-02"]);
    expect(dayChoices("America/New_York", now)).toEqual(["2026-12-31", "2027-01-01"]);
  });

  it("uses the next calendar date even when a daylight-saving day lasts 25 hours", () => {
    expect(dayChoices("Europe/Berlin", new Date("2026-10-24T22:30Z")))
      .toEqual(["2026-10-25", "2026-10-26"]);
  });

  it("restores times from older drafts and supports incomplete drafts", () => {
    expect(splitSlot("2027-01-01T9:05")).toEqual(["2027-01-01", "09:05"]);
    expect(splitSlot("T12:15")).toEqual(["", "12:15"]);
    expect(splitSlot("2027-01-01T")).toEqual(["2027-01-01", ""]);
    expect(splitSlot("2027-01-01T25:72")).toEqual(["2027-01-01", ""]);
  });

  it("identifies which input to correct before signing", () => {
    const now = Date.parse("2026-12-12T20:03:00Z");
    expect(slotError("T10:20", "Europe/Moscow", now)).toMatch(/дату/);
    expect(slotError("2026-12-12T", "Europe/Moscow", now)).toMatch(/время/);
    expect(slotError("2026-12-12T10:20", "Europe/Moscow", now)).toMatch(/прошло/);
    expect(slotError("2026-12-12T23:03", "Europe/Moscow", now)).toMatch(/прошло/);
    expect(slotError("2026-12-12T23:04", "Europe/Moscow", now)).toBe("");
    expect(slotError("2027-03-28T02:30", "Europe/Berlin", now)).toMatch(/не существует/);
  });
});
