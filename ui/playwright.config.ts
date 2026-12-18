import { defineConfig } from "@playwright/test";

/**
 * End-to-end tests against a running gateway (see ui/README.md, "End-to-end tests").
 * They use the installed Google Chrome, so no browser download is needed.
 */
export default defineConfig({
  testDir: "e2e",
  timeout: 180_000,
  expect: { timeout: 20_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:8095",
    channel: process.env.E2E_CHROME_CHANNEL ?? "chrome",
    viewport: { width: 1280, height: 860 },
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
});
