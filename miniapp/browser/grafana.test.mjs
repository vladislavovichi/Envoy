import assert from "node:assert/strict";
import { test } from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

test("opens Grafana with a fresh one-time link in the external browser", { timeout: 30_000 }, async () => {
  const server = await createServer({ server: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
  await server.listen();
  let browser;
  try {
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 390, height: 700 }, isMobile: true, hasTouch: true });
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
            checked_at: "2026-12-21T06:00:00Z",
            services: { telegram: "up", postgres: "up", redis: "disabled", caila: "up" },
            containers: { state: "disabled" },
          } });
        case "/miniapp/admin/settings":
          return route.fulfill({ json: {
            summary_enabled: false, summary_hour: 18, summary_timezone: "Europe/Moscow",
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
    await page.locator("summary").filter({ hasText: "Метрики" }).click();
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
