import assert from "node:assert/strict";
import { test } from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

test("filters meetings and keeps cancellation anchored with focus restoration", { timeout: 30_000 }, async t => {
  const server = await createServer({ server: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
  await server.listen();
  let browser;
  try {
    browser = await chromium.launch();
    const page = await browser.newPage({
      viewport: { width: 390, height: 700 }, isMobile: true, hasTouch: true, locale: "ru-RU",
    });
    page.setDefaultTimeout(4_000);
    await page.clock.setFixedTime(new Date("2026-12-21T06:00:00Z"));
    await page.route("https://telegram.org/**", route => route.fulfill({ body: "" }));
    await page.addInitScript(() => {
      window.Telegram = { WebApp: { initData: "meetings-fixture", colorScheme: "light", ready() {}, isVersionAtLeast: () => true } };
    });
    let cancellations = 0;
    await page.route("**/miniapp/**", async route => {
      const request = route.request();
      switch (new URL(request.url()).pathname) {
        case "/miniapp/admin/status": return route.fulfill({ status: 403, json: {} });
        case "/miniapp/meetings": return route.fulfill({ json: {
          timezone: "Europe/Moscow",
          meetings: [{
            id: "design-review", title: "Обсуждение макетов", place: "Кафе у метро",
            start: "2026-12-22T07:00:00Z", end: "2026-12-22T08:00:00Z",
            chat_id: 42, first_name: "Анна", reminder: null, reminder_available: true,
          }],
        } });
        case "/miniapp/meetings/design-review":
          assert.equal(request.method(), "DELETE");
          return ++cancellations === 1
            ? route.fulfill({ status: 500, json: { error: "unavailable" } })
            : route.fulfill({ json: { canceled: true } });
        default: return route.fulfill({ status: 404, json: {} });
      }
    });

    await page.goto(`http://127.0.0.1:${server.httpServer.address().port}/`);
    await t.test("previews a period and commits only on release", async () => {
      const filter = page.locator(".week-filter");
      const buttons = filter.locator("button");
      await buttons.first().waitFor();
      const first = await buttons.first().boundingBox();
      const last = await buttons.last().boundingBox();
      const selected = index => buttons.nth(index).getAttribute("aria-pressed");
      const client = await page.context().newCDPSession(page);
      const touch = (type, box) => client.send("Input.dispatchTouchEvent", {
        type, touchPoints: box ? [{ x: box.x + box.width / 2, y: box.y + box.height / 2 }] : [],
      });
      for (const end of ["touchCancel", "touchEnd"]) {
        await touch("touchStart", first);
        for (let step = 1; step <= 10; step++) {
          await touch("touchMove", { ...first, x: first.x + (last.x - first.x) * step / 10 });
        }
        await page.locator('.week-filter[data-dragging="true"]').waitFor();
        assert.equal(await selected(0), "true");
        await touch(end);
        await page.locator('.week-filter[data-dragging="false"]').waitFor();
        assert.equal(await selected(end === "touchCancel" ? 0 : 2), "true");
      }
      await touch("touchStart", first);
      await touch("touchMove", { ...first, y: first.y - 65 });
      await touch("touchEnd");
      assert.equal(await selected(2), "true");
      await client.detach();
      await page.emulateMedia({ reducedMotion: "reduce" });
      await buttons.first().tap();
      await filter.locator('button:first-child[aria-pressed="true"]').waitFor();
      assert.equal(await selected(0), "true");
      await buttons.first().press("ArrowRight");
      await page.keyboard.press("Space");
      assert.equal(await selected(1), "true");
      assert.equal(await filter.evaluate(el => getComputedStyle(el, "::before").transitionDuration), "0s");
      assert.equal(await page.locator("#meeting-agenda").evaluate(el => el.getAnimations().length), 0);
      await page.keyboard.press("Home");
      await page.keyboard.press("Enter");
      assert.equal(await selected(0), "true");
      await page.emulateMedia({ reducedMotion: "no-preference" });
    });
    await page.getByRole("button", { name: "Открыть детали встречи · Обсуждение макетов" }).tap();
    const opener = page.locator(".meeting-cancel");
    const meeting = page.locator(".hero");
    const dialog = page.getByRole("dialog", { name: "Отменить встречу?" });
    const keep = dialog.getByRole("button", { name: "Оставить встречу" });
    const confirm = dialog.getByRole("button", { name: "Отменить встречу" });
    await meeting.evaluate(node => Promise.all(node.getAnimations({ subtree: true }).map(animation => animation.finished)));
    await opener.tap({ trial: true });
    const anchor = await meeting.boundingBox();
    await opener.tap();
    await keep.waitFor();
    assert.equal(await keep.evaluate(node => node === document.activeElement), true);
    assert.equal(await dialog.getByText("Обсуждение макетов").isVisible(), true);
    await dialog.evaluate(node => Promise.all(node.getAnimations().map(animation => animation.finished)));
    const anchoredMeeting = await meeting.boundingBox();
    assert.ok(Math.abs(anchoredMeeting.y - anchor.y) < 1, JSON.stringify({ anchor, anchoredMeeting }));
    const mobileBounds = await dialog.boundingBox();
    assert.ok(mobileBounds.y + mobileBounds.height > 650 && mobileBounds.y + mobileBounds.height <= 700);
    if (process.env.ENVOY_EDITOR_SCREENSHOT) {
      await page.screenshot({ path: "/tmp/envoy-cancellation-mobile.png" });
    }
    await keep.tap();
    await dialog.waitFor({ state: "hidden" });
    await page.waitForFunction(() => document.activeElement?.matches(".meeting-cancel"));
    assert.equal(cancellations, 0);

    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.setViewportSize({ width: 960, height: 760 });
    await page.waitForFunction(() => document.documentElement.style.getPropertyValue("--unzoomed-height") === "760px");
    await opener.press("Enter");
    assert.equal(await dialog.evaluate(node => node.getAnimations().length), 0);
    const desktopBounds = await dialog.boundingBox();
    assert.ok(Math.abs(desktopBounds.y + desktopBounds.height / 2 - 380) < 2);
    if (process.env.ENVOY_EDITOR_SCREENSHOT) {
      await page.screenshot({ path: "/tmp/envoy-cancellation-desktop.png" });
    }
    await page.keyboard.press("Tab");
    assert.equal(await confirm.evaluate(node => node === document.activeElement), true);
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    await page.waitForFunction(() => document.activeElement?.matches(".meeting-cancel"));
    assert.equal(cancellations, 0);

    await opener.press("Space");
    await confirm.press("Enter");
    await dialog.getByText(/Не удалось отменить встречу/).waitFor();
    assert.equal(await confirm.evaluate(node => node === document.activeElement), true);
    assert.equal(cancellations, 1);
    await confirm.press("Enter");
    await page.getByText("Встреч на этот период нет.", { exact: true }).waitFor();
    assert.equal(await dialog.isVisible(), false);
    assert.equal(await page.getByRole("button", { name: "Обновить встречи" }).evaluate(node => node === document.activeElement), true);
    assert.equal(cancellations, 2);
  } finally {
    await browser?.close();
    await server.close();
  }
});

test("keeps a pending reminder across week filters and opens participant links in Telegram", { timeout: 30_000 }, async () => {
  const server = await createServer({ server: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
  await server.listen();
  let browser;
  try {
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 390, height: 700 }, isMobile: true, hasTouch: true });
    page.setDefaultTimeout(4_000);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.clock.setFixedTime(new Date("2026-12-21T06:00:00Z"));
    await page.route("https://telegram.org/**", route => route.fulfill({ body: "" }));
    await page.addInitScript(() => {
      window.Telegram = { WebApp: {
        initData: "meetings-fixture", ready() {}, isVersionAtLeast: () => true,
        openTelegramLink(url) { window.openedParticipant = url; },
      } };
    });
    const first = {
      id: "design", title: "Обсуждение макетов", place: "Кафе у метро",
      start: "2026-12-21T22:00:00Z", end: "2026-12-21T23:00:00Z",
      chat_id: 42, first_name: "Анна", username: "design_contact", reminder: null, reminder_available: true,
    };
    const next = {
      ...first, id: "review", title: "Проверка прототипа", start: "2026-12-29T07:00:00Z", end: null,
    };
    const update = Promise.withResolvers();
    await page.route("**/miniapp/**", async route => {
      const request = route.request();
      switch (new URL(request.url()).pathname) {
        case "/miniapp/admin/status": return route.fulfill({ status: 403, json: {} });
        case "/miniapp/meetings": return route.fulfill({ json: { timezone: "Europe/Moscow", meetings: [first, next] } });
        case "/miniapp/meetings/design/reminder":
          assert.equal(request.method(), "PATCH");
          assert.deepEqual(request.postDataJSON(), { enabled: true });
          await update.promise;
          return route.fulfill({ json: { reminder: "2026-12-21T21:30:00Z" } });
        default: return route.fulfill({ status: 404, json: {} });
      }
    });

    await page.goto(`http://127.0.0.1:${server.httpServer.address().port}/`);
    const featured = page.locator(".hero");
    await featured.getByRole("heading", { name: first.title }).waitFor();
    await page.locator(".agenda-list").getByRole("heading", { name: next.title }).waitFor();
    const allPeriods = page.getByRole("button", { name: "Все", exact: true });
    const nextPeriod = page.getByRole("button", { name: "Следующая", exact: true });
    await page.clock.setFixedTime(new Date("2026-12-21T21:35:00Z"));
    const search = page.getByRole("searchbox");
    const openSearch = page.getByRole("button", { name: "Поиск встреч" });
    await openSearch.tap();
    assert.equal(await search.evaluate(node => node === document.activeElement), true);
    await featured.getByText("Через 25 мин").waitFor();
    await search.fill("анна @design макет");
    if (process.env.ENVOY_EDITOR_SCREENSHOT) await page.screenshot({ path: "/tmp/ux20-search.png" });
    assert.equal(await page.locator("article").count(), 1);
    await search.fill("нет совпадений");
    await page.getByText(/Совпадений нет/).waitFor();
    await search.press("Escape");
    assert.equal(await search.inputValue(), "");
    await search.press("Escape");
    assert.equal(await openSearch.evaluate(node => node === document.activeElement), true);
    await openSearch.click();
    await page.getByRole("button", { name: "С напоминанием" }).tap();
    await page.getByText(/нет встреч с напоминанием/).waitFor();
    await page.getByRole("button", { name: "Показать все встречи" }).click();
    await allPeriods.press("ArrowLeft");
    assert.equal(await nextPeriod.evaluate(button => button === document.activeElement), true);
    assert.equal(await allPeriods.getAttribute("aria-pressed"), "true");
    await page.keyboard.press("Home");
    assert.equal(await allPeriods.evaluate(button => button === document.activeElement), true);
    await page.keyboard.press("End");
    await page.keyboard.press("Space");
    await featured.getByRole("heading", { name: next.title }).waitFor();
    assert.equal(await nextPeriod.getAttribute("aria-pressed"), "true");
    await allPeriods.press("Enter");
    const heading = featured.getByRole("heading", { name: first.title });
    const beforeExpand = await heading.boundingBox();
    await featured.getByRole("button", { name: /Открыть детали встречи/ }).tap();
    const afterExpand = await heading.boundingBox();
    assert.equal(afterExpand.x, beforeExpand.x);
    assert.equal(afterExpand.width, beforeExpand.width);
    await featured.getByRole("link", { name: "@design_contact" }).tap();
    assert.equal(await page.evaluate(() => window.openedParticipant), "https://t.me/design_contact");

    if (process.env.ENVOY_EDITOR_SCREENSHOT) {
      await page.screenshot({ path: "/tmp/envoy-react-agenda-mobile.png" });
      await page.setViewportSize({ width: 960, height: 760 });
      await page.waitForFunction(() => document.documentElement.style.getPropertyValue("--unzoomed-height") === "760px");
      await page.screenshot({ path: "/tmp/envoy-react-agenda-desktop.png" });
    }

    const download = page.waitForEvent("download");
    await featured.getByText("В календарь (.ics)").click();
    const file = await download;
    assert.equal(file.suggestedFilename(), "envoy-2026-12-22.ics");
    const content = await (await file.createReadStream()).toArray();
    assert.match(Buffer.concat(content).toString(), /DTEND:20261221T230000Z/);
    await page.evaluate(() => Object.defineProperty(navigator, "clipboard", {
      value: { writeText: async text => { window.copied = text; } },
    }));
    await featured.getByText("Скопировать детали").click();
    assert.match(await page.evaluate(() => window.copied), /01:00 – 02:00 · Europe\/Moscow/);
    const bell = featured.getByRole("button", { name: "Напоминание о встрече" });
    await bell.click();
    try {
      await featured.getByText("Меняем напоминание…").waitFor();
      assert.equal(await bell.isDisabled(), true);
      await page.getByRole("button", { name: "Следующая", exact: true }).click();
      await featured.getByRole("heading", { name: next.title }).waitFor();
      await page.getByRole("button", { name: "Все", exact: true }).click();
      await featured.getByRole("heading", { name: first.title }).waitFor();
      assert.equal(await bell.isDisabled(), true);
    } finally {
      update.resolve();
    }
    await featured.getByText("Напоминание включено", { exact: true }).waitFor();
    assert.equal(await bell.getAttribute("aria-pressed"), "true");
    assert.equal(await bell.isEnabled(), true);
    await page.evaluate(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await featured.getByText("Напоминание включено", { exact: true }).waitFor({ state: "detached" });
    assert.equal(await bell.getAttribute("aria-pressed"), "false");
  } finally {
    await browser?.close();
    await server.close();
  }
});
