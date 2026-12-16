import { expect, it } from "vitest";
import { ApiClient } from "../src/api";
import { filterMeetings, meetingTimes } from "../src/meetings";

it("requests only the signed user's meetings", async () => {
  const api = new ApiClient("", "signed", async (path, init) => {
    expect(path).toBe("/miniapp/meetings");
    expect(new Headers(init?.headers).get("Authorization")).toBe("tma signed");
    return Response.json({ meetings: [], timezone: "UTC" });
  });
  expect((await api.meetings()).meetings).toEqual([]);
});

it("updates the reminder and cancels a specific meeting with signed init data", async () => {
  const api = new ApiClient("", "signed", async (path, init) => {
    expect(new Headers(init?.headers).get("Authorization")).toBe("tma signed");
    if (init?.method === "PATCH") {
      expect(path).toBe("/miniapp/meetings/meeting-id/reminder");
      expect(JSON.parse(String(init.body))).toEqual({ enabled: false });
      return Response.json({ reminder: null });
    }
    expect(init?.method).toBe("DELETE");
    expect(path).toBe("/miniapp/meetings/meeting-id");
    return Response.json({ canceled: true });
  });
  expect(await api.setMeetingReminder("meeting-id", false)).toEqual({ reminder: null });
  expect(await api.cancelMeeting("meeting-id")).toEqual({ canceled: true });
});

it("shows both dates when a meeting crosses midnight in the bot timezone", () => {
  const times = meetingTimes("2026-12-01T20:30:00Z", "2026-12-01T21:30:00Z", "Europe/Moscow");
  expect(times).toContain("23:30");
  expect(times).toContain("2 дек");
  expect(times).toContain("00:30");
  expect(meetingTimes("2026-12-01T20:30:00Z", null, "Europe/Moscow")).toBe("23:30");
});

it("uses Monday in the bot timezone across New Year", () => {
  const events = ["2027-01-03T20:59Z", "2027-01-03T21:00Z", "2027-01-10T21:00Z"]
    .map((start, index) => ({
      id: String(index), start, end: null, chat_id: 1, place: null, reminder: null, reminder_available: false,
    }));
  const filter = (week: "this" | "next" | "all") =>
    filterMeetings(events, "Europe/Moscow", week, new Date("2026-12-31T12:00Z"));
  expect(filter("this")).toEqual([events[0]]);
  expect(filter("next")).toEqual([events[1]]);
  expect(filter("all")).toEqual(events);
});
