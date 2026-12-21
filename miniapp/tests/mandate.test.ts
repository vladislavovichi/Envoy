import { describe, expect, it } from "vitest";

import { ApiClient, type Fetch } from "../src/api";
import { MiniApp } from "../src/app";
import { fromBase64Url, toBase64Url } from "../src/base64";
import { OwnerKey, SEED_KEY, publicKeyOf, signBytes } from "../src/crypto";
import { DRAFT_KEY, DraftStore } from "../src/draft";
import {
  DEPOSIT_WARNING,
  buildMandate,
  formBounds,
  readMeetingMandate,
  requiredFields,
  zonedIso,
  type MeetingState,
} from "../src/mandate";
import { MemoryStore } from "../src/storage";
import { stores } from "../src/telegram";
import schema from "../src/generated/mandate.schema.json";
import vectors from "./fixtures/vectors.json";

const STATE = vectors.meeting.state as MeetingState;

interface Recorded {
  url: string;
  body: string;
  headers: string;
}

class FakeServer {
  readonly requests: Recorded[] = [];
  readonly redeemed = new Map<string, string>();
  active = { enrolled: false, mandate: null as null | Record<string, unknown>, delegation: null };
  dropNextConfirm = false;
  private counter = 0;

  fetch: Fetch = async (url, init) => {
    const body = String(init?.body ?? "");
    this.requests.push({ url, body, headers: JSON.stringify(init?.headers ?? {}) });
    const path = new URL(url).pathname;
    if (path === "/miniapp/mandates/active") return this.json(this.active);
    if (path === "/miniapp/challenges") {
      const parsed = JSON.parse(body) as { purpose: string };
      this.counter += 1;
      return this.json({
        id: `c${this.counter}`,
        purpose: parsed.purpose,
        bytes_to_sign: toBase64Url(new TextEncoder().encode(`challenge-${this.counter}`)),
        expires_at: "2026-12-01T12:10:00+00:00",
      });
    }
    const match = /\/miniapp\/challenges\/(.+)\/signature/.exec(path);
    if (match) {
      const id = match[1]!;
      const signature = (JSON.parse(body) as { signature: string }).signature;
      const previous = this.redeemed.get(id);
      if (previous !== undefined && previous !== signature) return this.json({ error: "challenge_used" }, 409);
      this.redeemed.set(id, signature);
      this.active = { ...this.active, enrolled: true };
      if (this.dropNextConfirm) {
        this.dropNextConfirm = false;
        throw new TypeError("network connection lost");
      }
      return this.json({ enrolled: true });
    }
    return this.json({ error: "not_found" }, 404);
  };

  private json(value: unknown, status = 200): Response {
    return new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
  }
}

function build(secure = new MemoryStore(), device = new MemoryStore()) {
  const server = new FakeServer();
  const app = new MiniApp(
    new ApiClient("https://envoy.example", "query_id=1&hash=abc", server.fetch),
    new OwnerKey(secure),
    new DraftStore(device, secure),
  );
  return { server, app, secure, device };
}

describe("shared vectors", () => {
  it("signs the Python Ed25519 vector byte for byte", async () => {
    const seed = fromBase64Url(vectors.ed25519.seed);
    expect(toBase64Url(await publicKeyOf(seed))).toBe(vectors.ed25519.public_key);
    const signature = await signBytes(seed, fromBase64Url(vectors.ed25519.message));
    expect(toBase64Url(signature)).toBe(vectors.ed25519.signature);
  });

  it("adds the deposit and private calendar sections the server validates", () => {
    const state = vectors.meeting_deposit.state as MeetingState;
    expect(buildMandate(state)).toEqual(vectors.meeting_deposit.mandate);
  });

  it("includes the meeting timezone and signs the explicit retention preference", () => {
    expect(buildMandate(STATE)).not.toHaveProperty("keep_across_weeks");
    expect(buildMandate({ ...STATE, keep_across_weeks: true })).toMatchObject({
      meeting_timezone: STATE.timezone,
      keep_across_weeks: true,
    });
  });

  it("refuses a deposit that is not a whole number of Stars in range", () => {
    expect(() => buildMandate({ ...STATE, deposit_stars: 1.5 })).toThrow("Укажите залог целым числом");
    expect(() => buildMandate({ ...STATE, deposit_stars: 10001 })).toThrow("Укажите залог целым числом");
  });

  it("warns that compensation is a gift, not a refund", () => {
    expect(DEPOSIT_WARNING).toContain("подарок");
    expect(DEPOSIT_WARNING).toContain("Сумма залога не возвращается");
  });

  it("rejects calendar dates that would silently roll into a different day", () => {
    expect(() => buildMandate({ ...STATE, slots: ["2026-02-30T10:00"] })).toThrow("Проверьте дату и время");
  });

  it("explains how to correct an unknown time zone", () => {
    expect(() => buildMandate({ ...STATE, timezone: "unknown" })).toThrow("Укажите часовой пояс");
  });

  it("rejects a time skipped by the daylight-saving transition", () => {
    expect(() => zonedIso("2026-03-29T02:30", "Europe/Berlin")).toThrow("не существует");
  });

  it("requires a whole number of negotiation rounds", () => {
    expect(() => buildMandate({ ...STATE, max_rounds: 2.5 })).toThrow("Укажите число раундов");
  });

  it("builds the meeting mandate the server validates", () => {
    expect(buildMandate(STATE)).toEqual(vectors.meeting.mandate);
  });

  it("restores signed preferences and time priority from the active mandate", () => {
    const state = {
      ...STATE,
      slots: ["2026-12-04T23:00/2026-12-05T00:30", "2026-12-03T10:00/11:00", "2026-12-03T09:00"],
      confirm_before_agreeing: false,
      private_calendar: true,
      keep_across_weeks: true,
      deposit_stars: 25,
    };
    const body = buildMandate(state);
    expect(readMeetingMandate(body, "UTC")).toEqual(state);
    expect(buildMandate(readMeetingMandate(body, "UTC")!, body, "UTC")).toEqual(body);
  });

  it("keeps the original instants and additional rules of a legacy mandate", () => {
    const { meeting_timezone, ...old } = vectors.meeting.mandate;
    const body = { ...old, limits: { ...old.limits, session_deadline: "PT4H" } };
    const state = readMeetingMandate(body, "UTC")!;
    expect(state.slots[0]).toBe("2026-12-03T09:00");
    const updated = buildMandate({ ...state, slots: [state.slots[0] + "/10:00", ...state.slots.slice(1)] }, body, "UTC");
    expect(updated).toEqual({
      ...body,
      issues: [{ ...old.issues[0], ends: [null, "2026-12-03T10:00:00+00:00", null] }, old.issues[1]],
    });
  });

  it("derives the form from the generated server schema", () => {
    const built = buildMandate(STATE);
    for (const field of requiredFields()) expect(built).toHaveProperty(field);
    const properties = Object.keys((schema as { properties: Record<string, unknown> }).properties);
    for (const key of Object.keys(built)) expect(properties).toContain(key);
    expect(formBounds().reservation).toEqual({ min: 0, max: 1 });
    expect(formBounds().maxRounds.min).toBe(1);
  });

  it("converts local slots with the named time zone", () => {
    expect(zonedIso("2026-07-01T10:00", "Europe/Berlin")).toBe("2026-07-01T10:00:00+02:00");
    expect(zonedIso("2026-12-01T10:00", "Europe/Berlin")).toBe("2026-12-01T10:00:00+01:00");
    expect(() => buildMandate({ ...STATE, slots: [] })).toThrow();
  });
});

describe("owner signing", () => {
  it("publishes a single edited time against the mandate displayed in the editor", async () => {
    const { server, app } = build();
    const body = vectors.meeting_deposit.mandate;
    server.active.mandate = { id: "displayed", version: 3, attestation: "owner", body };
    const displayed = (await app.init()).mandate!;
    const state = readMeetingMandate(body, "UTC")!;
    await app.preparePublish({ ...state, slots: ["2026-12-10T10:00", ...state.slots.slice(1)] }, displayed, "UTC");
    const { params } = JSON.parse(server.requests.at(-1)!.body);
    expect(params.expected_mandate_id).toBe("displayed");
    expect(params.body).toEqual({
      ...body,
      issues: expect.any(Array),
      utility: { ...body.utility, value_functions: { ...body.utility.value_functions, time: expect.any(Object) } },
    });
    expect(params.body.issues[0].choices).toContain("2026-12-10T10:00:00+03:00");
    expect(params.body.issues[1]).toEqual(body.issues[1]);
  });

  it("binds cancellation to the displayed mandate and waits for confirmation", async () => {
    const { server, app } = build();
    server.active.mandate = { id: "displayed", version: 3, attestation: "platform", body: vectors.meeting_deposit.mandate };
    const displayed = (await app.init()).mandate!;
    server.active.mandate = { ...server.active.mandate, id: "new", version: 4 };
    await app.approve(await app.prepareEnroll());
    const pending = await app.prepareCancel(displayed);
    expect(JSON.parse(server.requests.at(-1)!.body)).toEqual({
      purpose: "cancel_mandate", params: { expected_mandate_id: "displayed" },
    });
    expect(server.redeemed.has(pending.challenge.id)).toBe(false);
  });

  it("never sends the private key and signs challenge bytes", async () => {
    const { server, app, secure } = build();
    await app.init();
    expect(app.mode).toBe("sign");
    const enroll = await app.prepareEnroll();
    const outcome = await app.approve(enroll);
    expect(outcome.status).toBe("confirmed");
    await app.approve(await app.preparePublish(STATE));
    const seed = secure.values.get(SEED_KEY)!;
    const seedHex = [...fromBase64Url(seed)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
    const traffic = JSON.stringify(server.requests);
    expect(traffic).not.toContain(seed);
    expect(traffic).not.toContain(seedHex);
    const publicKey = JSON.parse(server.requests.find((r) => r.url.endsWith("/challenges"))!.body).params.public_key;
    expect(publicKey).toBe(toBase64Url(await publicKeyOf(fromBase64Url(seed))));
  });

  it("keeps view and draft mode when SecureStorage is unsupported", async () => {
    const device = new MemoryStore();
    const { app } = build(new MemoryStore(false), device);
    await app.init();
    expect(app.mode).toBe("view");
    await expect(app.prepareEnroll()).rejects.toThrow("в актуальной версии Telegram");
    await expect(app.preparePublish(STATE)).rejects.toThrow("в актуальной версии Telegram");
    await app.saveDraft({ ...STATE, reservation: 0.4321, time_weight: 37 });
    const stored = device.values.get(DRAFT_KEY)!;
    expect(stored).not.toContain("0.4321");
    expect(stored).not.toContain("37");
    expect((await app.loadDraft(STATE)).places).toEqual(STATE.places);
  });

  it("keeps drafts available when Telegram advertises SecureStorage but reports UNSUPPORTED", async () => {
    const { secure } = stores({
      initData: "x",
      version: "9.0",
      isVersionAtLeast: () => true,
      ready: () => {},
      SecureStorage: {
        getItem: (_key, callback) => callback("UNSUPPORTED"),
        setItem: (_key, _value, callback) => callback?.("UNSUPPORTED"),
        removeItem: (_key, callback) => callback?.("UNSUPPORTED"),
      },
    });
    const server = new FakeServer();
    const device = new MemoryStore();
    const app = new MiniApp(
      new ApiClient("https://envoy.example", "x", server.fetch),
      new OwnerKey(secure),
      new DraftStore(device, secure),
    );

    await app.init();
    expect(app.mode).toBe("view");
    await expect(app.prepareEnroll()).rejects.toThrow("защищённого хранилища");
    expect(server.requests.some(({ url }) => url.endsWith("/challenges"))).toBe(false);
    await app.saveDraft({ ...STATE, places: ["Новая переговорная"], reservation: 0.4321 });
    expect(device.values.get(DRAFT_KEY)).not.toContain("0.4321");
    expect((await app.loadDraft(STATE)).places).toEqual(["Новая переговорная"]);
  });

  it("stores sensitive draft fields only encrypted", async () => {
    const { app, device } = build();
    await app.saveDraft({ ...STATE, reservation: 0.4321, time_weight: 37 });
    const stored = device.values.get(DRAFT_KEY)!;
    expect(stored).toContain("кафе");
    expect(stored).not.toContain("0.4321");
    expect(stored).not.toContain("time_weight");
    const loaded = await app.loadDraft({ ...STATE, reservation: 0.1, time_weight: 1 });
    expect(loaded.reservation).toBe(0.4321);
    expect(loaded.time_weight).toBe(37);
  });

  it("shows the actual server status after the connection drops post-signature", async () => {
    const { server, app } = build();
    await app.init();
    const pending = await app.prepareEnroll();
    server.dropNextConfirm = true;
    const outcome = await app.approve(pending);
    expect(outcome.status).toBe("confirmed");
    expect(outcome.active?.enrolled).toBe(true);
    const confirms = server.requests.filter((r) => r.url.endsWith("/signature"));
    expect(confirms).toHaveLength(2);
    expect(new Set(confirms.map((r) => r.body)).size).toBe(1);
  });

  it.each([
    [200, "<html>Gateway error</html>"],
    [200, "null"],
    [502, "<html>Gateway error</html>"],
  ])("retries the same signature after an unusable HTTP %i response", async (status, body) => {
    const { server, secure, device } = build();
    let first = true;
    const fetch: Fetch = async (url, init) => {
      const response = await server.fetch(url, init);
      if (first && url.endsWith("/signature")) {
        first = false;
        return new Response(body, { status });
      }
      return response;
    };
    const app = new MiniApp(
      new ApiClient("https://envoy.example", "x", fetch),
      new OwnerKey(secure),
      new DraftStore(device, secure),
    );
    await app.init();

    const outcome = await app.approve(await app.prepareEnroll());

    expect(outcome).toMatchObject({ status: "confirmed", result: { enrolled: true } });
    const confirms = server.requests.filter((r) => r.url.endsWith("/signature"));
    expect(confirms).toHaveLength(2);
    expect(new Set(confirms.map((r) => r.body)).size).toBe(1);
  });

  it("reports missing active status when the signature succeeds but refreshing fails", async () => {
    const { server, secure } = build();
    const app = new MiniApp(
      new ApiClient("https://envoy.example", "x", async (url, init) => {
        if (url.endsWith("/active") && server.active.enrolled) throw new TypeError("offline");
        return server.fetch(url, init);
      }),
      new OwnerKey(secure),
      new DraftStore(new MemoryStore(), new MemoryStore()),
    );
    await app.init();
    const outcome = await app.approve(await app.prepareEnroll());
    expect(outcome.status).toBe("confirmed");
    expect(outcome.active).toBeNull();
  });

  it("reports unknown status when every retry fails and refreshes from the server", async () => {
    const { server, app } = build();
    await app.init();
    const pending = await app.prepareEnroll();
    const original = server.fetch;
    server.fetch = async (url, init) => {
      if (url.endsWith("/signature")) throw new TypeError("offline");
      return original(url, init);
    };
    const failing = new MiniApp(
      new ApiClient("https://envoy.example", "x", server.fetch),
      new OwnerKey((app as unknown as { key: { secure: MemoryStore } }).key.secure),
      new DraftStore(new MemoryStore(), new MemoryStore()),
    );
    await failing.init();
    const outcome = await failing.approve(pending);
    expect(outcome.status).toBe("unknown");
    expect(outcome.active).not.toBeNull();
  });
});


it("publishes interval ends in chronological order across midnight", () => {
  const built = buildMandate({
    ...STATE,
    timezone: "Europe/Moscow",
    slots: ["2027-01-02T09:00/10:15", "2027-01-01T23:30/2027-01-02T00:15"],
  });
  expect(built.issues).toContainEqual({
    id: "time",
    kind: "datetime",
    choices: ["2027-01-01T23:30:00+03:00", "2027-01-02T09:00:00+03:00"],
    ends: ["2027-01-02T00:15:00+03:00", "2027-01-02T10:15:00+03:00"],
  });
});
