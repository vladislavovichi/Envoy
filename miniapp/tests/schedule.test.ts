import { describe, expect, it } from "vitest";
import { durationEnd, elapsedMinutes, calendarDay, copyWeekSlots, dayChoices, isPastWeekSlot, replaceDaySlots, slotError, slotIssue, splitSlot, weekStart } from "../src/schedule";

describe("time editor", () => {
  it("uses the meeting timezone at midnight and across New Year", () => {
    const now = new Date("2026-12-31T22:00:00Z");
    expect(dayChoices("Europe/Moscow", now)).toEqual(["2027-01-01", "2027-01-02"]);
    expect(dayChoices("America/New_York", now)).toEqual(["2026-12-31", "2027-01-01"]);
  });

  it("starts the week on Monday in the meeting timezone", () => {
    const now = new Date("2026-12-13T21:15:00Z");
    const [moscow] = dayChoices("Europe/Moscow", now);
    const [newYork] = dayChoices("America/New_York", now);
    expect(weekStart(moscow)).toBe("2026-12-14");
    expect(weekStart(newYork)).toBe("2026-12-07");
    expect(calendarDay(weekStart("2027-01-03"), 6)).toBe("2027-01-03");
  });

  it("leaves previous weeks out of the new schedule and still validates incomplete entries", () => {
    const monday = "2026-12-14";
    const slots = ["2026-12-13T23:30/2026-12-14T00:30", "2026-12-14T18:00", "T12:15", "2026-11-31T12:15"];
    expect(slots.filter(slot => !isPastWeekSlot(slot, monday))).toEqual(slots.slice(1));
  });

  it("skips incomplete and impossible dates without losing valid overnight slots", () => {
    const slots = [
      "T09:00",
      "2026-02-30T09:00",
      "2026-02-28T23:00/2026-02-29T01:00",
      "2026-02-28T23:00/2026-03-01T01:00",
    ];
    expect(copyWeekSlots(slots, 7, "UTC", Date.UTC(2026, 1, 1))).toEqual([
      "2026-03-07T23:00/2026-03-08T01:00",
    ]);
  });

  it("copies wall times in priority order, shifts overnight ends and skips elapsed slots", () => {
    const now = Date.parse("2026-12-14T12:00Z");
    const slots = ["2026-12-13T23:30/2026-12-14T00:30", "2026-12-07T08:00/09:00", "2026-12-09T15:00"];
    expect(copyWeekSlots(slots, 7, "Europe/Moscow", now)).toEqual([
      "2026-12-20T23:30/2026-12-21T00:30",
      "2026-12-16T15:00",
    ]);
  });

  it("edits a day without changing the rank of times from other days or weeks", () => {
    const first = "2026-12-14T18:00";
    const nextWeek = "2026-12-22T19:00";
    const removed = "2026-12-14T20:00";
    const other = "2026-12-15T21:00";
    expect(replaceDaySlots([first, nextWeek, removed, other], [0, 2], [
      { index: 0, value: "2026-12-14T18:30" },
      { index: undefined, value: "2026-12-14T21:30" },
      { index: undefined, value: "2026-12-14T22:30" },
    ])).toEqual(["2026-12-14T18:30", nextWeek, other, "2026-12-14T21:30", "2026-12-14T22:30"]);
  });

  it("uses the next calendar date even when a daylight-saving day lasts 25 hours", () => {
    expect(dayChoices("Europe/Berlin", new Date("2026-10-24T22:30Z")))
      .toEqual(["2026-10-25", "2026-10-26"]);
  });

  it("restores times from older drafts and supports incomplete drafts", () => {
    expect(splitSlot("2027-01-01T9:05")).toEqual(["2027-01-01", "09:05", ""]);
    expect(splitSlot("T12:15")).toEqual(["", "12:15", ""]);
    expect(splitSlot("2027-01-01T")).toEqual(["2027-01-01", "", ""]);
    expect(splitSlot("2027-01-01T25:72")).toEqual(["2027-01-01", "", ""]);
  });

  it("requires a finish after the start for edited intervals", () => {
    const now = Date.parse("2026-12-13T00:00:00Z");
    expect(splitSlot("2026-12-14T09:30/10:15")).toEqual(["2026-12-14", "09:30", "10:15"]);
    expect(slotError("2026-12-14T09:30/", "Europe/Moscow", now)).toMatch(/окончания/);
    expect(slotError("2026-12-14T09:30/09:30", "Europe/Moscow", now)).toMatch(/позже/);
    expect(slotError("2026-12-14T09:30/10:15", "Europe/Moscow", now)).toBe("");
    expect(slotError("2026-12-14T23:30/2026-12-15T00:15", "Europe/Moscow", now)).toBe("");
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

  it("allows an unchanged signed slot while rejecting new past times and duplicates", () => {
    const old = "2000-01-03T10:00/11:00";
    expect(slotIssue([old], "Europe/Moscow", [old])).toBeUndefined();
    expect(slotIssue([old, "2000-01-03T11:00"], "Europe/Moscow", [old])?.index).toBe(1);
    expect(slotIssue([old, old], "Europe/Moscow", [old])?.message).toContain("уже добавлено");
  });
});

it("measures presets across midnight and daylight saving changes", () => {
  expect(durationEnd("2026-12-22", "23:45", 60, "Europe/Moscow")).toEqual({ end: "00:45", overnight: true });
  expect(durationEnd("2026-03-08", "01:45", 30, "America/New_York")).toEqual({ end: "03:15", overnight: false });
  expect(elapsedMinutes("2026-03-08", "01:45", "03:15", false, "America/New_York")).toBe(30);
  expect(elapsedMinutes("2026-12-22", "23:45", "00:45", true, "UTC")).toBe(60);
  expect(durationEnd("2026-12-22", "", 60, "UTC")).toBeUndefined();
});
