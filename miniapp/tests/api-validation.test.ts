import { describe, expect, it } from "vitest";
import { ApiClient, ApiError } from "../src/api";
import { InvalidApiResponse } from "../src/api-validation";
import vectors from "./fixtures/vectors.json";

function client(body: unknown, status = 200) {
  return new ApiClient("", "telegram-init", async () =>
    new Response(JSON.stringify(body), { status }));
}

const mandate = vectors.meeting_deposit.mandate;
const status = { enrolled: true, owner_key: null, mandate: null, delegation: null };
const meeting = {
  id: "session", start: "2030-07-14T10:00:00Z", end: null, place: null, chat_id: 42,
  reminder: null, reminder_available: false,
};
const preferences = {
  auto_meeting_title: true, confirm_before_agreeing: false, private_calendar: false,
  keep_across_weeks: false, default_duration_minutes: 30, minimum_duration_minutes: 15,
  confirmation_timeout_minutes: 60,
};

describe("Mini App API response validation", () => {
  it("accepts nullable and optional fields and a previous-week meeting mandate", async () => {
    await expect(client(status).active()).resolves.toEqual({ ...status, mandate_key_required: false });
    await expect(client({ ...status, mandate_key_required: true }).active())
      .resolves.toMatchObject({ mandate_key_required: true });
    await expect(client({ ...status, previous_schedule: null }).active()).resolves.toMatchObject(status);
    await expect(client({ ...status, previous_schedule: mandate }).active())
      .resolves.toMatchObject({ previous_schedule: mandate });
    const data = { meetings: [meeting], timezone: "Europe/Moscow" };
    await expect(client(data).meetings()).resolves.toEqual(data);
    await expect(client(preferences).meetingPreferences()).resolves.toEqual(preferences);
  });

  it("reports missing and invalid fields at the API boundary", async () => {
    await expect(client({ enrolled: true }).active()).rejects.toThrow(InvalidApiResponse);
    await expect(client({ ...status, mandate_key_required: "true" }).active())
      .rejects.toThrow("mandates/active.mandate_key_required");
    await expect(client({ ...status, previous_schedule: { ...mandate, issues: [] } }).active())
      .rejects.toThrow("mandates/active.previous_schedule");
    await expect(client({ meetings: [{ ...meeting, start: 17 }], timezone: "UTC" }).meetings())
      .rejects.toThrow("meetings.meetings");
    await expect(client({ ...preferences, private_calendar: null }).updateMeetingPreferences({}))
      .rejects.toThrow("meeting-preferences.private_calendar");
  });

  it("preserves HTTP error reasons", async () => {
    const error = client({ error: "subscription_required" }, 403).active();
    await expect(error).rejects.toBeInstanceOf(ApiError);
    await expect(error).rejects.toMatchObject({ status: 403, reason: "subscription_required" });
  });
});
