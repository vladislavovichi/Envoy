import assert from "node:assert/strict";
import { test } from "node:test";
import { chromium } from "playwright";
import { createServer } from "vite";

test("confirms calendar removal in place and keeps a failed request retryable", { timeout: 30_000 }, async () => {
  const server = await createServer({ server: { host: "127.0.0.1", port: 0 }, logLevel: "error" });
  await server.listen();
  let browser;
  try {
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 390, height: 700 }, isMobile: true, hasTouch: true });
    page.setDefaultTimeout(4_000);
    await page.route("https://telegram.org/**", route => route.fulfill({ body: "" }));
    await page.addInitScript(() => {
      window.Telegram = { WebApp: { initData: "calendar-fixture", ready() {}, isVersionAtLeast: () => true } };
    });
    let requests = 0;
    const pending = Promise.withResolvers();
    await page.route("**/miniapp/profile/calendar", async route => {
      if (route.request().method() === "GET") return route.fulfill({ json: { connected: true } });
      assert.equal(route.request().method(), "DELETE");
      if (++requests === 1) {
        await pending.promise;
        return route.fulfill({ status: 500, json: {} });
      }
      return route.fulfill({ json: { connected: false } });
    });

    await page.goto(`http://127.0.0.1:${server.httpServer.address().port}/#calendar`);
    const trigger = page.getByRole("button", { name: "Удалить подключение" });
    const dialog = page.getByRole("dialog", { name: /Удалить сохранённые данные/ });
    const cancel = dialog.getByRole("button", { name: "Отмена" });
    const confirm = dialog.getByRole("button", { name: "Удалить подключение" });
    await trigger.tap();
    await cancel.waitFor();
    assert.equal(await cancel.evaluate(node => node === document.activeElement), true);
    await dialog.evaluate(node => Promise.all(node.getAnimations().map(animation => animation.finished)));
    const bounds = await dialog.boundingBox();
    assert.ok(bounds.y + bounds.height > 650 && bounds.y + bounds.height <= 700);
    if (process.env.ENVOY_EDITOR_SCREENSHOT) {
      await page.screenshot({ path: "/tmp/envoy-calendar-forget-mobile.png" });
    }
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    await trigger.evaluate(node => {
      if (node !== document.activeElement) throw new Error("Focus did not return to the removal trigger");
    });
    assert.equal(requests, 0);

    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.setViewportSize({ width: 960, height: 760 });
    await trigger.press("Enter");
    await dialog.waitFor();
    assert.equal(await dialog.evaluate(node => node.getAnimations().length), 0);
    const desktop = await dialog.boundingBox();
    assert.ok(Math.abs(desktop.y + desktop.height / 2 - 380) < 2);
    if (process.env.ENVOY_EDITOR_SCREENSHOT) {
      await page.screenshot({ path: "/tmp/envoy-calendar-forget-desktop.png" });
    }
    await confirm.press("Enter");
    try {
      await dialog.getByText("Удаляем подключение…").waitFor();
      await confirm.press("Enter");
      await page.keyboard.press("Escape");
      assert.equal(await dialog.isVisible(), true);
    } finally {
      pending.resolve();
    }
    await dialog.getByText(/Не удалось связаться с Envoy/).waitFor();
    assert.equal(requests, 1);
    const retry = dialog.getByRole("button", { name: "Повторить" });
    assert.equal(await retry.evaluate(node => node === document.activeElement), true);
    await retry.press("Enter");
    await dialog.waitFor({ state: "hidden" });
    await page.waitForFunction(() => document.activeElement?.id === "calendar-url");
    assert.equal(requests, 2);
    await page.setViewportSize({ width: 320, height: 720 });
    await page.goto(`http://127.0.0.1:${server.httpServer.address().port}/`);
    await page.locator("nav").getByText("Профиль").click();
    await page.locator("summary").filter({ hasText: "Telegram Business" }).click();
    await page.evaluate(() => Object.defineProperty(navigator, "clipboard", {
      value: { writeText: async () => { throw new Error("denied"); } },
    }));
    await page.getByRole("button", { name: "Скопировать команду /envoy" }).tap();
    const manual = page.locator(".copy-text textarea");
    assert.equal(await manual.inputValue(), "/envoy");
    assert.equal(await manual.evaluate(node => node.selectionEnd - node.selectionStart), 6);
    const box = await manual.boundingBox();
    assert.ok(box.y >= 0 && box.y + box.height <= (await page.locator("nav").boundingBox()).y);
    if (process.env.ENVOY_EDITOR_SCREENSHOT) await page.screenshot({ path: "/tmp/ux20-business.png" });
  } finally {
    await browser?.close();
    await server.close();
  }
});
