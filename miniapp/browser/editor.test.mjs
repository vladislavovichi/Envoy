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
        case "/miniapp/profile/calendar":
        case "/miniapp/profile/calendar/sync":
          return respond({ connected: true, checked_at: "2026-12-21T06:00:00Z", blocked_slots: 1, complete: true, busy_intervals: [["2026-12-22T07:15:00Z", "2026-12-22T07:45:00Z"]] });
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
    const copy = page.getByRole("button", { name: "Перенести на эту неделю" });
    await page.getByText("Нет действующих условий", { exact: true }).waitFor();
    assert.equal(await copy.isVisible(), false);
    await page.getByRole("button", { name: "Предыдущая неделя" }).click();
    if (process.env.ENVOY_EDITOR_SCREENSHOT) {
      await page.locator(".availability:visible").screenshot({ path: "/tmp/envoy-previous-week.png" });
    }
    await copy.click();
    assert.equal(await copy.isVisible(), false);
    await page.getByText("Яндекс · занято", { exact: true }).waitFor();
    await page.getByText("Занято в Яндекс Календаре", { exact: true }).waitFor();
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
    await page.getByRole("switch", { name: /Доступность из Яндекс Календаря/ }).check();
    await page.getByText("Свободные периоды на ближайшие 7 дней", { exact: true }).waitFor();
    await page.getByText(/10:45.*18:00/).waitFor();
    if (process.env.ENVOY_EDITOR_SCREENSHOT) {
      await page.locator(".availability:visible").screenshot({ path: "/tmp/envoy-calendar-driven.png" });
    }
    await review.click();
    await confirm.click();
    await page.getByText("Условия опубликованы.", { exact: true }).waitFor();
    assert.deepEqual(publish.params.body.calendar_schedule, {
      weekdays: [0, 1, 2, 3, 4], start_minute: 540, end_minute: 1080,
    });
    await page.reload();
    await page.getByRole("switch", { name: /Доступность из Яндекс Календаря/ }).waitFor();
    assert.equal(await page.getByRole("switch", { name: /Доступность из Яндекс Календаря/ }).isChecked(), true);
    await page.getByText("Действующие условия", { exact: true }).click();
    await page.locator(".active-choices").getByText("Свободные периоды на ближайшие 7 дней", { exact: true }).waitFor();
    assert.equal(await page.locator(".active-choices").getByText(/2000/).count(), 0);
    assert.deepEqual(unexpected, []);
  } finally {
    await browser?.close();
    await server.close();
  }
});


test("calendar settings synchronize and pause without deleting credentials", { timeout: 30_000 }, async () => {
  const server = await createServer({ server: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
  await server.listen();
  let browser;
  try {
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 390, height: 700 }, isMobile: true, locale: "ru-RU", timezoneId: "Europe/Moscow" });
    await page.route("https://telegram.org/**", route => route.fulfill({ body: "" }));
    await page.addInitScript(() => {
      window.Telegram = { WebApp: { initData: "calendar-fixture", colorScheme: "light", ready() {}, isVersionAtLeast: () => true } };
    });
    let connected = true;
    let syncs = 0;
    await page.route("**/miniapp/profile/calendar**", async route => {
      const request = route.request();
      if (request.method() === "PATCH") {
        connected = request.postDataJSON().enabled;
        return route.fulfill({ json: { connected, configured: true } });
      }
      if (request.method() === "POST") {
        syncs++;
        return route.fulfill({ json: { connected: true, checked_at: "2026-12-23T12:00:00Z", blocked_slots: 1, complete: true, busy_intervals: [["2026-12-24T10:00:00Z", "2026-12-24T11:00:00Z"]] } });
      }
      assert.equal(request.method(), "GET");
      return route.fulfill({ json: { connected, configured: true } });
    });
    await page.goto(`http://127.0.0.1:${server.httpServer.address().port}/#calendar`);
    await page.getByRole("button", { name: "Синхронизировать" }).click();
    await page.getByText("Недоступных вариантов времени: 1").waitFor();
    assert.equal(await page.locator(".calendar-busy-list li").count(), 1);
    if (process.env.ENVOY_EDITOR_SCREENSHOT) await page.screenshot({ path: "/tmp/envoy-calendar-settings.png" });
    await page.getByRole("button", { name: "Отключить", exact: true }).click();
    await page.getByText("Календарь отключён. Данные входа сохранены.").waitFor();
    assert.equal(await page.locator(".calendar-form").isVisible(), false);
    assert.equal(await page.locator(".calendar-busy").isVisible(), false);
    await page.getByRole("button", { name: "Включить календарь" }).click();
    await page.getByText("Недоступных вариантов времени: 1").waitFor();
    assert.equal(syncs, 2);
  } finally {
    await browser?.close();
    await server.close();
  }
});
