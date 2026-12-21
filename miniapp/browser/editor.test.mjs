import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

const vectors = JSON.parse(await readFile(new URL("../tests/fixtures/vectors.json", import.meta.url)));
const previous = structuredClone(vectors.meeting.mandate);
previous.meeting_timezone = "Europe/Moscow";
const previousTime = previous.issues.find(({ id }) => id === "time");
previousTime.choices = ["2026-12-15T10:00:00+03:00", "2026-12-17T16:30:00+03:00"];
previousTime.ends = ["2026-12-15T11:00:00+03:00", null];
previous.utility.value_functions.time.points = previousTime.choices.map(
  (choice, index) => [Date.parse(choice) / 1000, 1 - index],
);
const preferences = {
  auto_meeting_title: true, confirm_before_agreeing: false, private_calendar: false,
  keep_across_weeks: false, default_duration_minutes: 30, minimum_duration_minutes: 15,
  confirmation_timeout_minutes: 60,
};

test("copies the expired mandate's availability, publishes it and reopens the editor", { timeout: 30_000 }, async () => {
  const server = await createServer({ server: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
  await server.listen();
  let browser;
  try {
    browser = await chromium.launch();
    const page = await browser.newPage({
      viewport: { width: 390, height: 700 }, isMobile: true, hasTouch: true,
      locale: "ru-RU", timezoneId: "Europe/Moscow",
    });
    page.setDefaultTimeout(7_000);
    const unexpected = [];
    page.on("pageerror", error => unexpected.push(error.message));
    await page.clock.setFixedTime(new Date("2026-12-21T06:00:00Z"));
    await page.route("https://telegram.org/**", route => route.fulfill({ body: "" }));
    await page.addInitScript(seed => {
      const storage = () => {
        const values = new Map();
        return {
          getItem: (key, done) => done(null, values.get(key) ?? null),
          setItem: (key, value, done) => { values.set(key, value); done?.(null, true); },
          removeItem: (key, done) => { values.delete(key); done?.(null, true); },
        };
      };
      const secure = storage();
      secure.setItem("envoy_owner_seed", seed);
      window.Telegram = { WebApp: {
        initData: "browser-fixture", version: "9.0", colorScheme: "light",
        initDataUnsafe: { user: { first_name: "Анна" } },
        ready() {}, isVersionAtLeast: () => true,
        SecureStorage: secure, DeviceStorage: storage(),
      } };
    }, vectors.ed25519.seed);

    let active = null;
    let publish;
    let signature;
    await page.route("**/miniapp/**", async route => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (request.headers().authorization !== "tma browser-fixture") unexpected.push("Missing authorization");
      const respond = (json, status = 200) => route.fulfill({ json, status });
      switch (path) {
        case "/miniapp/admin/status": return respond({}, 403);
        case "/miniapp/profile/calendar": return respond({ connected: false });
        case "/miniapp/meeting-preferences": return respond(preferences);
        case "/miniapp/mandates/active": return respond({
          enrolled: true, owner_key: vectors.ed25519.public_key, recovery_key: null,
          mandate: active, previous_schedule: previous, delegation: null,
        });
        case "/miniapp/challenges":
          publish = request.postDataJSON();
          return respond({
            id: "publish", purpose: "mandate", bytes_to_sign: vectors.ed25519.message,
            expires_at: "2026-12-21T06:10:00Z",
          });
        case "/miniapp/challenges/publish/signature":
          signature = request.postDataJSON().signature;
          active = {
            id: "new-mandate", version: 5, attestation: "owner", body: publish.params.body,
            expires_at: "2026-12-27T21:00:00Z",
          };
          return respond({ mandate_id: active.id });
        default:
          unexpected.push(`${request.method()} ${path}`);
          return respond({ error: "unexpected_request" }, 404);
      }
    });

    const url = `http://127.0.0.1:${server.httpServer.address().port}/?view=editor`;
    await page.goto(url);
    const copy = page.getByRole("button", { name: "Скопировать на эту неделю" });
    await page.getByText("Нет действующих условий", { exact: true }).waitFor();
    await copy.click();
    await page.getByRole("textbox", { name: "Место 1" }).fill("Кафе у метро");
    await page.getByRole("button", { name: "Проверить условия" }).click();
    const confirm = page.getByRole("button", { name: "Подписать и опубликовать" });
    await confirm.click();
    await page.getByText("Условия опубликованы.", { exact: true }).waitFor();
    assert.equal(publish.purpose, "mandate");
    assert.equal(publish.params.expected_mandate_id, null);
    assert.deepEqual(publish.params.body.issues[0].choices, [
      "2026-12-22T10:00:00+03:00", "2026-12-24T16:30:00+03:00",
    ]);
    assert.deepEqual(publish.params.body.issues[0].ends, ["2026-12-22T11:00:00+03:00", null]);
    assert.equal(signature, vectors.ed25519.signature);

    await page.reload();

    await page.getByText("Действующие условия", { exact: true }).click();
    await page.locator(".active-details").getByText(/Версия 5/).waitFor();
    await page.locator(".active-choices").getByText("Кафе у метро", { exact: true }).waitFor();
    const review = page.getByRole("button", { name: "Проверить условия" });
    await review.scrollIntoViewIfNeeded();
    await review.click({ trial: true });
    const bounds = await review.boundingBox();
    assert.ok(bounds && bounds.x >= 0 && bounds.y >= 0 && bounds.x + bounds.width <= 390 && bounds.y + bounds.height <= 700);
    if (process.env.ENVOY_EDITOR_SCREENSHOT) {
      await page.screenshot({ path: process.env.ENVOY_EDITOR_SCREENSHOT });
    }
    assert.deepEqual(unexpected, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});
