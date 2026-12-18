/**
 * Phones and tablets: no page may scroll sideways, and below 1024 px the
 * sidebar is a top bar with a menu drawer. Runs after first-ten-minutes, which
 * creates the tickets server and the e2e-assistant app (each page also loads
 * without them).
 */
import { execSync } from "node:child_process";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

const REPO = path.resolve(import.meta.dirname, "../..");
const PASSWORD = process.env.E2E_PASSWORD ?? "correct-horse-battery-staple";
const BASE = process.env.E2E_BASE_URL ?? "http://localhost:8095";
const APP = "e2e-assistant";

const PAGES: [string, string][] = [
  ["/", "Overview"],
  ["/servers", "Servers"],
  ["/servers/new", "Add a server"],
  ["/servers/tickets", "tickets"],
  ["/approvals", "Approvals"],
  ["/tools", "Tools"],
  ["/apps", "Apps"],
  ["/apps/new", "Create an app"],
  [`/apps/${APP}`, APP],
  ["/sign-ins", "Sign-ins"],
  ["/activity", "Activity"],
  ["/try", "Try it"],
  ["/settings", "Settings"],
];

async function logIn(page: Page) {
  const cmd = process.env.E2E_ADMIN_LINK_CMD ?? "uv run mcpgw admin-link";
  const out = execSync(cmd, { cwd: REPO, encoding: "utf8" });
  const link = out.match(/https?:\/\/\S+\/setup#token=\S+/)?.[0];
  if (!link) throw new Error(`No setup link in the output of ${cmd}:\n${out}`);
  await page.goto(link.replace(/^https?:\/\/[^/]+/, BASE));
  await page.getByLabel("New password").fill(PASSWORD);
  await page.getByLabel("Type it again").fill(PASSWORD);
  await page.getByRole("button", { name: "Set password and log in" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
}

const sideways = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);

for (const width of [390, 768]) {
  test(`no page scrolls sideways at ${width} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 860 });
    await logIn(page);
    for (const [url, heading] of PAGES) {
      await page.goto(url);
      await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
      await page.waitForTimeout(400); // charts and lists settle
      expect(await sideways(page), `sideways scroll on ${url} at ${width} px`).toBeLessThanOrEqual(0);
    }
    // The login page too.
    await page.getByRole("button", { name: /Open menu/ }).click();
    await page.getByRole("dialog", { name: "Menu" }).getByRole("button", { name: "Log out" }).click();
    await expect(page.getByRole("heading", { name: "Log in" })).toBeVisible();
    expect(await sideways(page), `sideways scroll on the login page at ${width} px`).toBeLessThanOrEqual(0);
  });
}

test("menu drawer on a phone: opens, keeps focus, closes on Esc and on navigation", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await logIn(page);
  const menuButton = page.getByRole("button", { name: /Open menu/ });
  const drawer = page.getByRole("dialog", { name: "Menu" });
  await expect(page.getByRole("complementary", { name: "Main" })).toBeHidden(); // no sidebar
  await expect(menuButton).toBeVisible();

  await menuButton.click();
  await expect(drawer).toBeVisible();
  await expect(drawer.getByRole("link", { name: "Activity" })).toBeVisible();
  for (let i = 0; i < 14; i++) {
    await page.keyboard.press("Tab");
    expect(await drawer.evaluate((d) => d.contains(document.activeElement)), "focus stays in the drawer").toBe(true);
  }
  await page.keyboard.press("Escape");
  await expect(drawer).toBeHidden();
  await expect(menuButton).toBeFocused();

  await menuButton.click();
  await drawer.getByRole("link", { name: "Activity" }).click();
  await expect(page).toHaveURL(/\/activity$/);
  await expect(page.getByRole("heading", { level: 1, name: "Activity" })).toBeVisible();
  await expect(drawer).toBeHidden();

  // A click beside the drawer closes it too.
  await menuButton.click();
  await expect(drawer).toBeVisible();
  await page.mouse.click(380, 600);
  await expect(drawer).toBeHidden();
});

test("menu drawer with reduced motion only fades", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 390, height: 844 });
  await logIn(page);
  await page.getByRole("button", { name: /Open menu/ }).click();
  const drawer = page.getByRole("dialog", { name: "Menu" });
  await expect(drawer).toBeVisible();
  expect(await drawer.evaluate((d) => getComputedStyle(d).animationName)).toBe("fade-only");
});

test("desktop keeps the sidebar and has no menu button", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await logIn(page);
  await expect(page.getByRole("complementary", { name: "Main" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Open menu/ })).toBeHidden();
  const box = (await page.getByRole("complementary", { name: "Main" }).boundingBox())!;
  expect(Math.round(box.width), "sidebar width").toBe(228);
});
