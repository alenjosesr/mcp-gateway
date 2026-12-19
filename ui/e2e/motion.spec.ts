/**
 * Deleting a server straight from the server list, the switch's motion, and
 * reduced motion. Each test makes its own throwaway server through the API
 * (no sign-in, an address nobody answers), so it runs on a fresh stack or
 * after first-ten-minutes alike, and deletes what it made.
 */
import { execSync } from "node:child_process";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

const REPO = path.resolve(import.meta.dirname, "../..");
const PASSWORD = process.env.E2E_PASSWORD ?? "correct-horse-battery-staple";
const BASE = process.env.E2E_BASE_URL ?? "http://localhost:8095";
const CSRF = { "X-MCPGW-CSRF": "1" };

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

/** A server that is on, with no sign-in and no tools: nothing is lost when it goes. */
async function throwawayServer(page: Page, prefix: string): Promise<string> {
  const name = `${prefix}-${Date.now().toString(36)}`;
  const made = await page.request.post("/api/servers", { headers: CSRF, data: { name, url: `https://${name}.example.com/mcp` } });
  expect(made.status(), await made.text()).toBe(201);
  const on = await page.request.patch(`/api/servers/${name}`, { headers: CSRF, data: { state: "on" } });
  expect(on.ok(), await on.text()).toBe(true);
  return name;
}

async function removeIfLeft(page: Page, name: string) {
  await page.request.delete(`/api/servers/${name}`, { headers: CSRF });
}

test("deletes a server from the server list, and the row leaves", async ({ page }) => {
  await logIn(page);
  const name = await throwawayServer(page, "e2e-delete");
  await page.goto("/servers");
  const row = page.getByRole("row").filter({ has: page.getByRole("link", { name, exact: true }) });
  await expect(row).toBeVisible();
  await row.getByRole("button", { name: `Actions for ${name}` }).click();
  const menu = page.getByRole("menu");
  await expect(menu.getByRole("menuitem")).toHaveText(["Open", "Test", "Switch off", "Delete…"]);
  await menu.getByRole("menuitem", { name: "Delete…" }).click();
  const dialog = page.getByRole("dialog", { name: `Delete ${name}?` });
  await expect(dialog.getByText("No app uses it.")).toBeVisible();
  await dialog.getByRole("button", { name: `Delete ${name}` }).click();
  await expect(page.getByText(`${name} is deleted, with its rules and approvals.`)).toBeVisible();
  await expect(page.getByRole("link", { name, exact: true })).toHaveCount(0);
  expect((await page.request.get(`/api/servers/${name}`)).status()).toBe(404);
  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: "Servers" })).toBeVisible();
  await expect(page.getByRole("link", { name, exact: true })).toHaveCount(0);
});

/** Where the switch's thumb sits and how much of the track the accent fills. */
const look = (page: Page, name: string) =>
  page.getByRole("switch", { name: `${name} switched on` }).evaluate((el) => {
    const thumb = el.querySelector(".switch-thumb")!;
    const fill = el.querySelector(".switch-fill")!;
    return {
      checked: el.getAttribute("aria-checked"),
      x: new DOMMatrix(getComputedStyle(thumb).transform).m41,
      fill: getComputedStyle(fill).opacity,
      tick: getComputedStyle(el.querySelector(".sw-tick")!).strokeDashoffset,
    };
  });

test("the switch slides, fills and draws its tick, from the mouse and the keyboard", async ({ page }) => {
  await logIn(page);
  const name = await throwawayServer(page, "e2e-switch");
  try {
    await page.goto(`/servers/${name}`);
    const sw = page.getByRole("switch", { name: `${name} switched on` });
    await expect(sw).toHaveAttribute("aria-checked", "true");
    await expect.poll(() => look(page, name)).toMatchObject({ x: 20, fill: "1", tick: "0px" });
    await sw.click();
    await expect(sw).toHaveAttribute("aria-checked", "false");
    await expect(page.getByText(`${name} is switched off. Apps can't call it.`)).toBeVisible();
    await expect.poll(() => look(page, name)).toMatchObject({ x: 0, fill: "0", tick: "1px" });
    // Space and Enter, from the keyboard.
    await sw.focus();
    await page.keyboard.press("Space");
    await expect(sw).toHaveAttribute("aria-checked", "true");
    await expect(sw).not.toHaveAttribute("aria-busy", "true");
    await page.keyboard.press("Enter");
    await expect(sw).toHaveAttribute("aria-checked", "false");
    await expect(sw).not.toHaveAttribute("aria-busy", "true");
    expect((await page.request.get(`/api/servers/${name}`).then((r) => r.json())).state).toBe("off");
  } finally {
    await removeIfLeft(page, name);
  }
});

test("icons and the switch move by default, and not at all with reduced motion", async ({ page }) => {
  await logIn(page);
  const name = await throwawayServer(page, "e2e-still");
  const gear = () => page.locator("aside").getByRole("link", { name: "Settings" }).locator("svg .i-gear");
  const animationName = () => gear().evaluate((el) => getComputedStyle(el).animationName);
  try {
    await page.goto(`/servers/${name}`);
    // With motion: hovering Settings turns its gear.
    await page.locator("aside").getByRole("link", { name: "Settings" }).hover();
    await expect.poll(animationName).toBe("ic-gear");

    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.reload();
    await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();
    await page.mouse.move(600, 10);
    await page.locator("aside").getByRole("link", { name: "Settings" }).hover();
    for (const item of ["Overview", "Servers", "Settings"]) await page.locator("aside").getByRole("link", { name: item }).hover();
    expect(await animationName()).toBe("none");
    // No animation runs on any icon or switch, and the switch changes at once.
    const sw = page.getByRole("switch", { name: `${name} switched on` });
    await sw.click();
    await expect(sw).toHaveAttribute("aria-checked", "false");
    const running = await page.evaluate(
      () =>
        document
          .getAnimations()
          .map((a) => (a.effect as KeyframeEffect | null)?.target)
          .filter((t): t is Element => !!t && !!t.closest("svg.icon, .theme-glyph, .switch, .copy-glyph")).length,
    );
    expect(running).toBe(0);
    const durations = await sw.evaluate((el) =>
      [el, el.querySelector(".switch-thumb")!, el.querySelector(".switch-fill")!].map((x) => getComputedStyle(x).transitionDuration),
    );
    for (const d of durations) expect(d.split(",").every((v) => parseFloat(v) === 0)).toBe(true);
  } finally {
    await removeIfLeft(page, name);
  }
});
