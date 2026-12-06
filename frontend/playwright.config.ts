import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./tests",
  testMatch: "**/*.spec.ts",
  timeout: 180_000,
  expect: { timeout: 12_000 },
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  use: {
    ...devices["Desktop Chrome"],
    channel: process.env.M7_BROWSER_CHANNEL || undefined,
    baseURL: process.env.M7_BASE_URL || "http://127.0.0.1:8080",
    trace: "off",
    screenshot: "off",
  },
});
