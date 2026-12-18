// Screenshots of the demo for the README. Run `make demo` first, then from ui/:
//   DEMO_URL=http://localhost:8080 node scripts/screenshots.mjs
// Pages that show a full app key are left out on purpose.
// SCREENS_DIR writes somewhere else (to review without touching the README's
// images) and SCREENS_WIDTH sets the viewport width, e.g. 390 for a phone.
import { chromium } from "@playwright/test";
import { mkdirSync } from "node:fs";
import path from "node:path";

const BASE = process.env.DEMO_URL ?? "http://localhost:8080";
const PASSWORD = process.env.DEMO_PASSWORD ?? "mcp-gateway-demo";
const OUT = path.resolve(process.env.SCREENS_DIR ?? path.join(import.meta.dirname, "../../docs/images/screens"));
const WIDTH = Number(process.env.SCREENS_WIDTH ?? 1440);
mkdirSync(OUT, { recursive: true });

const browser = await chromium.launch({ channel: "chrome" });
const context = await browser.newContext({
  baseURL: BASE,
  viewport: { width: WIDTH, height: WIDTH < 800 ? 844 : 900 },
  deviceScaleFactor: 2,
  colorScheme: "dark",
});
const page = await context.newPage();

await page.goto("/");
await page.getByLabel("Password").fill(PASSWORD);
await page.getByRole("button", { name: "Log in" }).click();
await page.getByRole("heading", { name: "Overview" }).waitFor();

async function shot(name, url, prepare) {
  await page.goto(url);
  await page.waitForLoadState("networkidle");
  if (prepare) await prepare();
  await page.waitForTimeout(1500); // entrance animations, count-ups, chart wipe
  await page.screenshot({ path: path.join(OUT, `${name}.png`) });
  console.log("wrote", name);
}

await shot("overview", "/");
await shot("servers", "/servers");
await shot("server-detail", "/servers/tickets");
await shot("approvals", "/approvals");
await shot("apps", "/apps");
await shot("app-detail", "/apps/support-assistant");
await shot("activity", "/activity");
await shot("tools", "/tools");
await shot("sign-ins", "/sign-ins");
await shot("add-server", "/servers/new");
await shot("try-it", "/try", async () => {
  await page.getByLabel("App", { exact: true }).selectOption("support-assistant");
  await page.getByLabel("Tool, as apps see it").fill("tickets_delete_ticket");
  await page.getByRole("button", { name: "Explain" }).click();
  await page.getByText(/No rule gives/).first().waitFor();
});

await context.close();
await browser.close();
