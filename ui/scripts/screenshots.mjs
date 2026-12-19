// Screenshots of the demo for the README, in the dark and the light theme.
// Run `make demo` first, give the demo traffic about 40 minutes (or the 1-hour
// charts are mostly empty), then from ui/:
//   DEMO_URL=http://localhost:8080 node scripts/screenshots.mjs
// Each page is written as <name>-dark.png and <name>-light.png, cropped to the
// part worth seeing. Pages that show a full app key are left out on purpose.
// SHOTS=approvals,try-it takes only those; SCREENS_DIR writes somewhere else
// (to review without touching the README's images).
//
// For the Approvals shot, change a tool first so there is a word diff to show:
// with SAMPLE_TEST_HOOKS=1, the sample tickets server takes a new get_ticket
// description from `POST /control {"suffix": "..."}`; then press Test on the
// tickets server page (or wait for the next tool listing).
import { chromium } from "@playwright/test";
import { mkdirSync } from "node:fs";
import path from "node:path";

const BASE = process.env.DEMO_URL ?? "http://localhost:8080";
const PASSWORD = process.env.DEMO_PASSWORD ?? "mcp-gateway-demo";
const OUT = path.resolve(process.env.SCREENS_DIR ?? path.join(import.meta.dirname, "../../docs/images/screens"));
const ONLY = process.env.SHOTS ? new Set(process.env.SHOTS.split(",")) : null;
mkdirSync(OUT, { recursive: true });

// The page's content column at 1440 px wide (the menu on the left is left out), with a margin.
const COLUMN = { x: 280, width: 1136 };

/** The content column from the top of the page down to `bottom` (page pixels). */
const column = (bottom) => ({ ...COLUMN, y: 12, height: Math.round(bottom) + 20 - 12 });

/** Where `locator` is on the page, not in the window. */
async function pageBox(page, locator) {
  const box = await locator.first().boundingBox();
  if (!box) throw new Error(`not on the page: ${locator}`);
  const scrollY = await page.evaluate(() => window.scrollY);
  return { ...box, y: box.y + scrollY };
}

/** The bottom edge of `locator`, in page pixels. */
const bottomOf = async (page, locator) => {
  const box = await pageBox(page, locator);
  return box.y + box.height;
};

/** A box around `locator` with a margin. */
async function around(page, locator, margin = 20) {
  const box = await pageBox(page, locator);
  return { x: box.x - margin, y: box.y - margin, width: box.width + 2 * margin, height: box.height + 2 * margin };
}

const section = (page, heading) =>
  page.locator("main section").filter({ has: page.getByRole("heading", { name: heading }) });

// name, address, and what to do before the shot; `prepare` returns the clip (none: the whole window).
const SHOTS = [
  ["overview", "/"],
  [
    "approvals",
    "/approvals",
    async (page) => column(await bottomOf(page, page.locator("main section").filter({ hasText: "get_ticket" }))),
  ],
  ["app-detail", "/apps/support-assistant", async (page) => column(await bottomOf(page, section(page, "What it may use")))],
  // A small margin: the cards above and below are 20 px away.
  ["context-budget", "/apps/support-assistant", async (page) => around(page, section(page, /Context budget/), 12)],
  [
    "try-it",
    "/try",
    async (page) => {
      await page.getByLabel("App", { exact: true }).selectOption("support-assistant");
      await page.getByLabel("Tool, as apps see it").fill("tickets_search_tickets");
      await page.getByRole("button", { name: "Explain" }).click();
      await page.locator("main").getByLabel("text").first().fill("vpn");
      await page.getByRole("button", { name: /Run as support-assistant/ }).click();
      await page.getByRole("dialog").getByRole("button").last().click();
      const answer = page.getByText("Text 1", { exact: true });
      await answer.waitFor();
      await page.waitForTimeout(600);
      // The first answer box: its label, the text, and the box's border below it.
      return column((await bottomOf(page, answer)) + 64);
    },
  ],
  ["activity", "/activity", async () => column(880)],
  [
    "notifications",
    "/settings",
    async (page) => {
      const s = section(page, "Notifications");
      await s.scrollIntoViewIfNeeded();
      await page.waitForTimeout(600);
      return around(page, s);
    },
  ],
  [
    "servers",
    "/servers",
    async (page) => {
      await page.getByRole("button", { name: "Actions for tickets" }).click();
      const menu = page.getByRole("menu");
      await menu.waitFor();
      await page.waitForTimeout(500);
      return column(Math.max(await bottomOf(page, menu), await bottomOf(page, page.locator("main section"))));
    },
  ],
  ["server-detail", "/servers/tickets", async (page) => column(await bottomOf(page, section(page, /^Tools/)))],
  ["tools", "/tools", async (page) => column(await bottomOf(page, page.locator("main section").last()))],
  ["add-server", "/servers/new", async () => column(880)],
  ["sign-ins", "/sign-ins", async (page) => column(await bottomOf(page, page.locator("main section").last()))],
];

const browser = await chromium.launch({ channel: "chrome" });
for (const theme of ["dark", "light"]) {
  const context = await browser.newContext({
    baseURL: BASE,
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 2,
    colorScheme: theme, // the console follows the system theme until someone picks one
  });
  const page = await context.newPage();
  await page.goto("/");
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("heading", { name: "Overview" }).waitFor();

  for (const [name, url, prepare] of SHOTS) {
    if (ONLY && !ONLY.has(name)) continue;
    await page.goto(url);
    await page.waitForLoadState("networkidle");
    await page.waitForTimeout(1500); // entrance animations, count-ups, chart wipe
    const clip = prepare ? await prepare(page) : undefined;
    // A clip is in page pixels, so a full-page shot reaches parts below the window.
    await page.screenshot({ path: path.join(OUT, `${name}-${theme}.png`), clip, fullPage: Boolean(clip) });
    console.log("wrote", `${name}-${theme}`);
  }
  await context.close();
}
await browser.close();
