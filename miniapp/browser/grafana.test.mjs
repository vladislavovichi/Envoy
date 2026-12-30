import assert from "node:assert/strict";
import { test } from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

test("reveals admin controls and opens Grafana with a fresh external link", { timeout: 30_000 }, async () => {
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
      window.grafanaLinks = [];
      window.Telegram = { WebApp: {
        initData: "browser-fixture", version: "9.0", colorScheme: "light",
        ready() {}, isVersionAtLeast: () => true,
        openLink: (url, options) => window.grafanaLinks.push({
          url, options, duringClick: window.event?.type === "click",
        }),
      } };
    });

    let issued = 0;
    const dashboard = "https://monitor.example.org/d/envoy";
    const loginUrl = n => `https://monitor.example.org/envoy-login?ticket=${n}`;
    await page.route("**/miniapp/**", async route => {
      const request = route.request();
      switch (new URL(request.url()).pathname) {
        case "/miniapp/admin/status":
          return route.fulfill({ json: {
            server_version: "1.2.3rc4",
            checked_at: "2026-12-21T06:00:00Z",
            services: { telegram: "up", postgres: "up", redis: "disabled", caila: "up" },
            containers: { state: "disabled" },
          } });
        case "/miniapp/admin/settings":
          return route.fulfill({ json: {
            summary_enabled: false, summary_hour: 18, summary_timezone: "Europe/Moscow",
            caila: { model: "GigaChat", available: ["GigaChat", "GigaChat-Pro"] },
            grafana_auth_proxy: true, grafana_url: dashboard,
          } });
        case "/miniapp/admin/grafana/login":
          assert.equal(request.method(), "POST");
          assert.equal(request.headers().authorization, "tma browser-fixture");
          return route.fulfill({ json: { url: loginUrl(++issued) } });
        default:
          return route.fulfill({ status: 404, json: {} });
      }
    });

    await page.goto(`http://127.0.0.1:${server.httpServer.address().port}/?view=admin`);
    await page.getByText("Версия сервера 1.2.3rc4", { exact: true }).waitFor();
    const settings = page.locator("summary").filter({ hasText: "Настройки бота" });
    const metrics = page.locator("summary").filter({ hasText: "Метрики" });
    const toggle = page.getByRole("checkbox", { name: "Отправлять сводку каждый день" });
    const expanded = summary => summary.evaluate(node => node.parentElement.open);
    const settle = summary => summary.evaluate(node => Promise.allSettled(
      node.parentElement.getAnimations({ subtree: true }).map(animation => animation.finished),
    ));
    const anchor = (await settings.boundingBox()).y;
    await settings.tap();
    assert.equal(await expanded(settings), true);
    assert.match(await settings.evaluate(node =>
      getComputedStyle(node.parentElement, "::details-content").transitionProperty), /block-size/);
    await settle(settings);
    assert.equal((await settings.boundingBox()).y, anchor);
    assert.ok((await metrics.boundingBox()).y > anchor + 200);
    await settings.press("Tab");
    assert.equal(await toggle.evaluate(node => node === document.activeElement), true);
    await toggle.press("Space");
    assert.equal(await toggle.isChecked(), true);
    await settings.press("Enter");
    await settings.press("Space");
    await settle(settings);
    assert.equal(await expanded(settings), true);
    assert.equal(await toggle.isChecked(), true);
    await settings.press("Enter");
    await page.keyboard.press("Tab");
    assert.equal(await metrics.evaluate(node => node === document.activeElement), true);
    await metrics.press("Space");
    const open = page.getByRole("button", { name: /Открыть Grafana/ });
    await open.click();
    assert.deepEqual(await page.evaluate(() => window.grafanaLinks), [
      { url: loginUrl(1), options: { try_browser: "chrome" }, duringClick: true },
    ]);

    await open.click();
    await page.getByText("Ссылка готова. Нажмите ещё раз, чтобы открыть Grafana.").waitFor();
    await page.clock.setFixedTime(new Date("2026-12-21T06:01:01Z"));
    const refreshed = page.waitForResponse("**/miniapp/admin/grafana/login");
    await open.click();
    await refreshed;
    await open.click();
    assert.deepEqual(await page.evaluate(() => window.grafanaLinks.map(link => link.url)), [
      loginUrl(1), loginUrl(3),
    ]);
    assert.equal(page.context().pages().length, 1);
    if (process.env.ENVOY_ADMIN_SCREENSHOTS) {
      await page.locator(".app-views").evaluate(node => { node.scrollTop = 0; });
      await page.screenshot({ path: `${process.env.ENVOY_ADMIN_SCREENSHOTS}/envoy-admin-mobile.png` });
      await page.locator(".system-toggle").tap();
      await page.screenshot({ path: `${process.env.ENVOY_ADMIN_SCREENSHOTS}/envoy-admin-metrics.png` });
      await page.locator(".system-toggle").tap();
    }

    const device = page.locator("summary").filter({ hasText: "Данные на этом устройстве" });
    const remove = page.getByRole("button", { name: "Удалить ключ и черновики" });
    const dialog = page.getByRole("dialog", { name: "Удалить ключ и черновики?" });
    const cancel = dialog.getByRole("button", { name: "Отмена" });
    await device.tap();
    await remove.tap();
    await cancel.waitFor();
    await dialog.evaluate(node => Promise.allSettled(node.getAnimations().map(animation => animation.finished)));
    const sheet = await dialog.boundingBox();
    assert.ok(sheet.y + sheet.height > 650 && sheet.y + sheet.height <= 700);
    await cancel.tap();
    await dialog.waitFor({ state: "hidden" });
    assert.equal(await remove.evaluate(node => node === document.activeElement), true);

    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.setViewportSize({ width: 1160, height: 800 });
    await page.evaluate(() => { document.documentElement.dataset.theme = "dark"; });
    await settings.press("Space");
    assert.equal(await expanded(settings), true);
    assert.equal(await settings.evaluate(node => node.parentElement.getAnimations({ subtree: true }).length), 0);
    assert.equal(await toggle.isChecked(), true);
    assert.ok((await settings.boundingBox()).x > (await page.locator(".system-status").boundingBox()).x);
    if (process.env.ENVOY_ADMIN_SCREENSHOTS) {
      await page.locator(".app-views").evaluate(node => { node.scrollTop = 0; });
      await page.screenshot({ path: `${process.env.ENVOY_ADMIN_SCREENSHOTS}/envoy-admin-desktop.png` });
    }

    await remove.press("Enter");
    assert.equal(await cancel.evaluate(node => node === document.activeElement), true);
    assert.equal(await dialog.evaluate(node => node.getAnimations().length), 0);
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    assert.equal(await remove.evaluate(node => node === document.activeElement), true);
    if (process.env.ENVOY_GRAFANA_SCREENSHOT) {
      await page.setViewportSize({ width: 320, height: 700 });
      await open.scrollIntoViewIfNeeded();
      await page.screenshot({ path: process.env.ENVOY_GRAFANA_SCREENSHOT });
    }
  } finally {
    await browser?.close();
    await server.close();
  }
});
