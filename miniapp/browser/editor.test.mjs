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
      const keyStorage = localStorage.getItem("test-no-owner-key");
      if (!keyStorage) secure.setItem("envoy_owner_seed", seed);
      window.Telegram = { WebApp: {
        initData: "browser-fixture", version: "9.0", colorScheme: "light",
        initDataUnsafe: { user: { first_name: "Анна" } },
        ready() {}, isVersionAtLeast: () => true,
        SecureStorage: keyStorage === "unsupported" ? undefined : secure, DeviceStorage: storage(),
      } };
    }, vectors.ed25519.seed);

    let active = null;
    let requiresKey = false;
    let calendarConnected = true;
    let calendarSyncs = 0;
    let policyChallenge;
    let publish;
    let platformPublish;
    let signature;
    await page.route("**/miniapp/**", async route => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (request.headers().authorization !== "tma browser-fixture") unexpected.push("Missing authorization");
      const respond = (json, status = 200) => route.fulfill({ json, status });
      switch (path) {
        case "/miniapp/admin/status": return respond({}, 403);
        case "/miniapp/meetings": return respond({ timezone: "Europe/Moscow", meetings: [] });
        case "/miniapp/profile/calendar/sync":
          calendarSyncs++;
          // The sync response uses the same interval window as the calendar status.
          // falls through
        case "/miniapp/profile/calendar":
          return respond(calendarConnected ? {
            connected: true, checked_at: "2026-12-21T06:00:00Z",
            checked_from: "2026-12-21T06:00:00Z", checked_until: "2026-12-28T06:00:00Z",
            blocked_slots: 1, complete: true,
            busy_intervals: [["2026-12-22T07:15:00Z", "2026-12-22T07:45:00Z"]],
            reserved_intervals: [["2026-12-22T08:00:00Z", "2026-12-22T08:30:00Z"]],
          } : { connected: false, configured: true });
        case "/miniapp/meeting-preferences": return respond(preferences);
        case "/miniapp/mandates/active": return respond({
          enrolled: true, owner_key: vectors.ed25519.public_key, recovery_key: null,
          mandate_key_required: requiresKey,
          mandate: active, previous_schedule: previous, delegation: null,
        });
        case "/miniapp/challenges": {
          const challenge = request.postDataJSON();
          if (challenge.purpose === "mandate_policy") policyChallenge = challenge.params.required;
          else publish = challenge;
          return respond({
            id: challenge.purpose, purpose: challenge.purpose, bytes_to_sign: vectors.ed25519.message,
            expires_at: "2026-12-21T06:10:00Z",
          });
        }
        case "/miniapp/challenges/mandate_policy/signature":
          assert.equal(request.postDataJSON().signature, vectors.ed25519.signature);
          requiresKey = policyChallenge;
          return respond({ mandate_key_required: requiresKey });
        case "/miniapp/challenges/mandate/signature":
          signature = request.postDataJSON().signature;
          active = {
            id: "new-mandate", version: 5, attestation: "owner", body: publish.params.body,
            expires_at: "2026-12-27T21:00:00Z",
          };
          return respond({ mandate_id: active.id });
        case "/miniapp/mandates/publish":
          assert.equal(requiresKey, false);
          platformPublish = request.postDataJSON();
          active = { ...active, id: "platform-mandate", version: 6, attestation: "platform", body: platformPublish.body };
          return respond({ mandate_id: active.id });
        default:
          unexpected.push(`${request.method()} ${path}`);
          return respond({ error: "unexpected_request" }, 404);
      }
    });

    const url = `http://127.0.0.1:${server.httpServer.address().port}/?view=editor`;
    await page.goto(new URL("/", url).href);
    const availability = page.getByRole("button", { name: "Настроить доступность" });
    await availability.waitFor();
    for (const width of [320, 390]) {
      await page.setViewportSize({ width, height: 700 });
      await page.evaluate(() => document.fonts.ready);
      for (const button of [availability, page.getByRole("button", { name: "Задать условия встречи" })]) {
        const box = await button.boundingBox();
        assert.ok(box && box.x >= 0 && box.x + box.width <= width && box.height >= 44);
      }
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    }
    await availability.tap();
    const copy = page.getByRole("button", { name: "Перенести на эту неделю" });
    await page.getByText("Нет действующих условий", { exact: true }).waitFor();
    assert.equal(await page.getByRole("heading", { name: "Условия встречи" })
      .evaluate(node => node === document.activeElement), true);
    assert.equal(await copy.isVisible(), false);
    const keyPolicy = page.getByRole("checkbox", { name: "Подпись условий только с устройства с ключом" });
    assert.equal(await keyPolicy.isChecked(), false);
    const calendarMode = page.getByRole("switch", { name: /Доступность из Яндекс Календаря/ });
    await calendarMode.waitFor();
    const previousWeek = page.getByRole("button", { name: "Предыдущая неделя" });
    const nextWeek = page.getByRole("button", { name: "Следующая неделя" });
    const week = page.locator(".week-viewport");
    const firstDay = () => week.locator("[data-day]").first().getAttribute("data-day");
    const waitForWeek = day => week.locator(`[data-day="${day}"]:first-child`).waitFor();
    await week.scrollIntoViewIfNeeded();
    const weekBounds = await week.boundingBox();
    const navigation = page.locator(".week-nav");
    const navigationBounds = await navigation.boundingBox();
    const period = navigation.locator("[aria-live]");
    const initialPeriod = await period.textContent();
    const client = await page.context().newCDPSession(page);
    async function swipe(dx, duringDrag, release = "touchEnd") {
      const { x: left, y: top, width, height } = await week.boundingBox();
      const x = Math.round(left + width / 2);
      const y = Math.round(top + height / 2);
      await client.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x, y }] });
      for (const fraction of [.5, 1]) {
        await client.send("Input.dispatchTouchEvent", {
          type: "touchMove", touchPoints: [{ x: x + dx * fraction, y }],
        });
      }
      await duringDrag?.();
      await client.send("Input.dispatchTouchEvent", { type: release, touchPoints: [] });
    }

    assert.equal(await firstDay(), "2026-12-21");
    const track = week.locator(".week-track");
    const translation = () => track.evaluate(node => new DOMMatrix(getComputedStyle(node).transform).m41);
    await track.evaluate(node => {
      node.addEventListener("transitionrun", () => { node.dataset.settleStarted = "true"; }, { once: true });
    });
    await swipe(-80, async () => {
      await page.waitForFunction(() => new DOMMatrix(getComputedStyle(document.querySelector(".week-track")).transform).m41 === -80);
      assert.equal(await firstDay(), "2026-12-21");
      assert.equal(await period.textContent(), initialPeriod);
      const preview = week.locator('[data-preview="1"]');
      const previewBounds = await preview.boundingBox();
      assert.ok(previewBounds.x < weekBounds.x + weekBounds.width - 75);
      assert.equal(await preview.locator("strong").first().textContent(), "28");
      assert.equal(await preview.getByRole("button").count(), 0);
      if (process.env.ENVOY_EDITOR_SCREENSHOT) {
        await page.screenshot({ path: "/tmp/envoy-week-drag-mobile.png" });
      }
    });
    await waitForWeek("2026-12-28");
    await week.locator('[data-settle-started="true"]').waitFor();
    await track.evaluate(node => Promise.all(node.getAnimations().map(animation => animation.finished)));
    assert.equal(await translation(), 0);
    assert.deepEqual(await week.boundingBox(), weekBounds);
    assert.deepEqual(await navigation.boundingBox(), navigationBounds);
    assert.notEqual(await period.textContent(), initialPeriod);
    if (process.env.ENVOY_EDITOR_SCREENSHOT) {
      await page.locator(".availability").screenshot({ path: "/tmp/envoy-week-settled-mobile.png" });
    }
    await previousWeek.press("Enter");
    assert.equal(await firstDay(), "2026-12-21");
    assert.equal(await previousWeek.evaluate(node => node === document.activeElement), true);
    await swipe(14);
    assert.equal(await firstDay(), "2026-12-21");
    assert.equal(await page.locator(".day-sheet").isVisible(), false);
    await swipe(-80, undefined, "touchCancel");
    assert.equal(await firstDay(), "2026-12-21");
    await page.waitForFunction(() => new DOMMatrix(getComputedStyle(document.querySelector(".week-track")).transform).m41 === 0);
    await swipe(80, () => nextWeek.press("Enter"));
    await waitForWeek("2026-12-28");
    await previousWeek.press("Enter");
    await waitForWeek("2026-12-21");
    await swipe(80);
    await waitForWeek("2026-12-14");
    if (process.env.ENVOY_EDITOR_SCREENSHOT) {
      await page.locator(".availability").screenshot({ path: "/tmp/envoy-previous-week.png" });
    }
    await swipe(-80);
    await waitForWeek("2026-12-21");
    await previousWeek.press("Enter");
    await waitForWeek("2026-12-14");
    await page.emulateMedia({ reducedMotion: "reduce" });
    await nextWeek.tap();
    await waitForWeek("2026-12-21");
    assert.equal(await week.evaluate(node => node.getAnimations({ subtree: true }).length), 0);
    await swipe(-80, async () => assert.equal(await translation(), 0));
    await waitForWeek("2026-12-28");
    await previousWeek.press("Space");
    await previousWeek.press("Space");
    assert.equal(await firstDay(), "2026-12-14");
    await copy.click();
    await page.getByRole("button", { name: "Отменить перенос" }).click();
    await waitForWeek("2026-12-14");
    await copy.click();
    assert.equal(await copy.isVisible(), false);
    await page.getByText("Яндекс · занято", { exact: true }).waitFor();
    await page.getByText("Занято в Яндекс Календаре", { exact: true }).waitFor();
    const day = week.locator('[data-day="2026-12-22"]');
    await day.press("PageDown");
    await waitForWeek("2026-12-28");
    assert.equal(await page.evaluate(() => document.activeElement.dataset.day), "2026-12-29");
    await page.getByRole("button", { name: "Сегодня", exact: true }).click();
    await waitForWeek("2026-12-21");
    await page.keyboard.press("ArrowRight");
    assert.equal(await day.evaluate(node => node === document.activeElement), true);
    const daySheet = page.locator(".day-sheet");
    const closeDay = daySheet.getByRole("button", { name: "Закрыть", exact: true });
    await day.press("Enter");
    const durationButtons = daySheet.locator(".duration-choices button");
    const durationWidths = () => durationButtons.evaluateAll(buttons => buttons.map(button => button.offsetWidth));
    await daySheet.locator("#day-end-1").fill("11:15");
    await daySheet.locator(".duration-choices .muted").waitFor();
    const customWidths = await durationWidths();
    await daySheet.getByRole("button", { name: "Задать длительность 90 мин" }).tap();
    assert.deepEqual(await durationWidths(), customWidths);
    assert.equal(await daySheet.locator("#day-end-1").inputValue(), "11:30");
    await daySheet.locator("#day-clock-1").fill("23:45");
    await daySheet.getByRole("button", { name: "Задать длительность 30 мин" }).click();
    assert.equal(await daySheet.locator("#day-end-1").inputValue(), "00:15");
    assert.equal(await daySheet.locator("#day-overnight-1").isChecked(), true);
    await daySheet.getByRole("button", { name: "Удалить время 1" }).click();
    await daySheet.getByRole("button", { name: "Вернуть интервал" }).press("Enter");
    assert.equal(await daySheet.locator("#day-clock-1").inputValue(), "23:45");
    await page.keyboard.press("Escape");
    await daySheet.waitFor({ state: "hidden" });
    await day.press("Enter");
    assert.equal(await daySheet.evaluate(node => node.getAnimations().length), 0);
    await page.keyboard.press("Tab");
    assert.equal(await closeDay.evaluate(node => node === document.activeElement), true);
    const dayGrip = daySheet.locator(".day-grip");
    async function pullDay(distance, release = "touchEnd", duringDrag) {
      const { x: left, y: top, width, height } = await dayGrip.boundingBox();
      const x = Math.round(left + width / 2);
      const y = Math.round(top + height / 2);
      await client.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x, y }] });
      for (const fraction of [.25, .6, .9, 1]) {
        await client.send("Input.dispatchTouchEvent", {
          type: "touchMove", touchPoints: [{ x, y: y + distance * fraction }],
        });
      }
      await page.waitForFunction(dy => document.querySelector(".day-sheet").style.getPropertyValue("--day-pull") === dy + "px", distance);
      await duringDrag?.();
      await client.send("Input.dispatchTouchEvent", { type: release, touchPoints: [] });
    }

    await pullDay(40, "touchEnd", async () => {
      assert.equal(await daySheet.evaluate(node => getComputedStyle(node).transform), "none");
    });
    assert.equal(await daySheet.isVisible(), true);
    await pullDay(140, "touchCancel");
    assert.equal(await daySheet.isVisible(), true);
    await pullDay(140);
    await daySheet.waitFor({ state: "hidden" });
    await page.waitForFunction(() => document.activeElement?.getAttribute("data-day") === "2026-12-22");
    await day.press("Enter");
    await daySheet.waitFor({ state: "visible" });
    await page.keyboard.press("Escape");
    await daySheet.waitFor({ state: "hidden" });
    await page.waitForFunction(() => document.activeElement?.getAttribute("data-day") === "2026-12-22");
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await day.scrollIntoViewIfNeeded();
    const beforeSheet = await week.boundingBox();
    await daySheet.evaluate(node => {
      node.addEventListener("transitionrun", event => {
        if (event.target === node && event.propertyName === "transform" && !event.pseudoElement) {
          node.dataset.transitionStarted = "true";
        }
      });
    });
    await day.tap();
    await page.locator('.day-sheet[data-transition-started="true"]').waitFor();
    assert.equal(await daySheet.evaluate(node => node.open && node.contains(document.activeElement)), true);
    await daySheet.evaluate(node => Promise.all(node.getAnimations().map(animation => animation.finished)));
    assert.equal(await daySheet.evaluate(node => getComputedStyle(node).transform), "none");
    assert.deepEqual(await week.boundingBox(), beforeSheet);
    const mobileSheet = await daySheet.boundingBox();
    assert.ok(Math.abs(mobileSheet.y + mobileSheet.height - 700) < 1);
    if (process.env.ENVOY_EDITOR_SCREENSHOT) {
      await page.screenshot({ path: "/tmp/envoy-day-sheet-mobile.png" });
    }
    await pullDay(80, "touchEnd", async () => {
      assert.equal((await daySheet.boundingBox()).y, mobileSheet.y + 80);
      assert.deepEqual(await week.boundingBox(), beforeSheet);
      if (process.env.ENVOY_EDITOR_SCREENSHOT) {
        await page.screenshot({ path: "/tmp/envoy-day-sheet-pull.png" });
      }
    });
    const settleDay = () => page.waitForFunction(() =>
      document.querySelector(".day-sheet").getAnimations().every(animation => animation.playState === "finished"));
    await settleDay();
    assert.deepEqual(await daySheet.boundingBox(), mobileSheet);
    await pullDay(140);
    await daySheet.waitFor({ state: "hidden" });
    assert.equal(await day.evaluate(node => node === document.activeElement), true);
    await settleDay();
    // Chromium can consume a tap immediately after a synthetic fling to stop momentum.
    await page.waitForTimeout(500);
    await day.tap();
    await page.locator(".day-sheet[open]").waitFor();
    await settleDay();
    await page.setViewportSize({ width: 960, height: 760 });
    assert.equal(await dayGrip.isVisible(), false);
    const desktopSheet = await daySheet.boundingBox();
    assert.ok(desktopSheet.y > 0 && desktopSheet.y + desktopSheet.height < 760);
    if (process.env.ENVOY_EDITOR_SCREENSHOT) {
      await page.screenshot({ path: "/tmp/envoy-day-sheet-desktop.png" });
    }
    await page.setViewportSize({ width: 390, height: 700 });
    await closeDay.tap();
    await daySheet.waitFor({ state: "hidden" });
    await page.waitForFunction(() => document.activeElement?.getAttribute("data-day") === "2026-12-22");
    if (process.env.ENVOY_EDITOR_SCREENSHOT) {
      await daySheet.evaluate(node => Promise.allSettled(node.getAnimations().map(animation => animation.finished)));
      for (const width of [320, 960]) {
        await page.setViewportSize({ width, height: 760 });
        await page.locator(".availability").screenshot({ path: `/tmp/envoy-week-${width}.png` });
      }
      await page.setViewportSize({ width: 390, height: 700 });
    }
    const summary = page.locator("summary").filter({ hasText: /^Дополнительно$/ });
    const timezone = page.getByLabel("Часовой пояс", { exact: true });
    const settings = summary.locator("..");
    await page.emulateMedia({ reducedMotion: "reduce" });
    assert.equal(await timezone.isVisible(), false);
    await summary.press("Enter");
    assert.equal(await timezone.isVisible(), true);
    assert.equal(await settings.evaluate(node => node.getAnimations({ subtree: true }).length), 0);
    assert.equal(await summary.evaluate(node => node === document.activeElement), true);
    await summary.press("Space");
    assert.equal(await timezone.isVisible(), false);
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await summary.scrollIntoViewIfNeeded();
    const summaryBounds = await summary.boundingBox();
    await summary.tap();
    await settings.evaluate(node => Promise.all(node.getAnimations({ subtree: true }).map(animation => animation.finished)));
    assert.equal(await timezone.inputValue(), "Europe/Moscow");
    assert.ok(Math.abs((await summary.boundingBox()).y - summaryBounds.y) < 1);
    if (process.env.ENVOY_EDITOR_SCREENSHOT) {
      await settings.screenshot({ path: "/tmp/envoy-mandate-settings.png" });
    }
    await summary.tap();
    await page.getByRole("button", { name: /Изменить часовой пояс/ }).tap();
    await page.waitForFunction(() => document.activeElement?.id === "timezone");
    await timezone.fill("UTC");
    await page.getByRole("button", { name: /Как на устройстве/ }).click();
    assert.equal(await timezone.inputValue(), "Europe/Moscow");
    const priorities = page.locator("summary").filter({ hasText: "Приоритеты и ограничения" });
    await priorities.click();
    const weight = page.locator("#weight");
    const previousWeight = await weight.inputValue();
    await page.getByRole("button", { name: "Важнее место" }).click();
    assert.equal(await weight.inputValue(), "25");
    await page.getByRole("button", { name: "Поровну" }).click();
    assert.equal(await weight.inputValue(), "50");
    await weight.fill(previousWeight);
    await priorities.click();
    const place = number => page.getByRole("textbox", { name: "Место " + number, exact: true });
    await place(1).fill("");
    await place(1).evaluate(input => {
      const clipboardData = new DataTransfer();
      clipboardData.setData("text/plain", "Кафе у метро\nПарк");
      input.dispatchEvent(new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData }));
    });
    assert.equal(await place(2).inputValue(), "Парк");
    await place(2).press("Alt+ArrowUp");
    assert.equal(await place(1).inputValue(), "Парк");
    const remove = page.getByRole("button", { name: "Удалить место 1" });
    await remove.tap();
    await page.getByRole("button", { name: "Вернуть место" }).press("Enter");
    assert.equal(await place(1).inputValue(), "Парк");
    await remove.click();
    assert.equal(await place(1).inputValue(), "Кафе у метро");
    await keyPolicy.click();
    await page.getByRole("button", { name: "Включить", exact: true }).click();
    await page.getByText("Подпись ключом владельца обязательна.").waitFor();
    assert.equal(await keyPolicy.isChecked(), true);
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

    await page.goto(url);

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

    await page.evaluate(() => localStorage.setItem("test-no-owner-key", "1"));
    await page.reload();
    await keyPolicy.waitFor();
    assert.equal(await keyPolicy.isChecked(), true);
    await keyPolicy.click();
    await page.getByText("Для подписи используйте устройство, на котором создан ключ владельца.").waitFor();
    assert.equal(requiresKey, true);
    assert.equal(await keyPolicy.isChecked(), true);

    await page.evaluate(() => localStorage.removeItem("test-no-owner-key"));
    await page.reload();
    await keyPolicy.click();
    await page.getByRole("button", { name: "Выключить", exact: true }).click();
    await page.getByText("Публикация с подписью Envoy доступна.").waitFor();
    assert.equal(await keyPolicy.isChecked(), false);

    await page.evaluate(() => localStorage.setItem("test-no-owner-key", "unsupported"));
    await page.reload();
    await keyPolicy.waitFor();
    assert.equal(await keyPolicy.isDisabled(), true);
    await review.click();
    await page.getByRole("button", { name: "Опубликовать", exact: true }).click();
    await page.getByText("Условия опубликованы.", { exact: true }).waitFor();
    assert.equal(platformPublish.expected_mandate_id, "new-mandate");
    await calendarMode.check();
    await page.waitForFunction(() => document.querySelector(".calendar-free")?.textContent.includes("11:30"));
    assert.ok(calendarSyncs > 0);
    await calendarMode.uncheck();
    await page.locator(".week-viewport").waitFor();
    await calendarMode.check();
    const workingHours = page.locator(".calendar-work-hours");
    for (const [label, count] of [["Выходные", 2], ["Все дни", 7], ["Будни", 5]]) {
      await workingHours.getByRole("button", { name: label }).tap();
      assert.equal(await workingHours.locator("input:checked").count(), count);
    }
    for (const width of [320, 390, 960]) {
      await page.setViewportSize({ width, height: 800 });
      const presets = await workingHours.locator(".preset-row button").evaluateAll(buttons =>
        buttons.map(button => button.offsetWidth));
      assert.ok(Math.max(...presets) - Math.min(...presets) <= 1);
      const [start, end] = await workingHours.locator('input[type="time"]').evaluateAll(inputs =>
        inputs.map(input => input.getBoundingClientRect().top));
      if (width > 370) assert.equal(start, end);
      await workingHours.scrollIntoViewIfNeeded();
      assert.equal(await workingHours.evaluate(node => node.scrollWidth <= node.clientWidth), true);
      if (process.env.ENVOY_CALENDAR_SCREENSHOT) {
        await workingHours.screenshot({ path: `/tmp/envoy-calendar-driven-${width}.png` });
      }
    }
    await review.click();
    await page.getByRole("button", { name: "Опубликовать", exact: true }).click();
    await page.getByText("Условия опубликованы.", { exact: true }).waitFor();
    assert.deepEqual(platformPublish.body.calendar_schedule, {
      weekdays: [0, 1, 2, 3, 4], start_minute: 540, end_minute: 1080,
    });
    calendarConnected = false;
    await page.reload();
    await calendarMode.waitFor();
    assert.equal(await calendarMode.isChecked(), true);
    await page.getByText("Действующие условия", { exact: true }).click();
    const activeChoices = page.locator(".active-choices");
    await activeChoices.getByText("Свободные периоды на ближайшие 7 дней", { exact: true }).waitFor();
    assert.doesNotMatch(await activeChoices.textContent(), /2000/);
    await calendarMode.click();
    await page.locator(".week-viewport").waitFor();
    assert.equal(await calendarMode.count(), 0);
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
