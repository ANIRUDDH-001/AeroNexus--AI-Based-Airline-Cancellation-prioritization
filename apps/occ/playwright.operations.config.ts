import { defineConfig, devices } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { homedir } from "node:os";
import { join } from "node:path";

// Real-data runs use an already supervised local API and console. Disable artifact capture.
const baseURL = process.env.OCC_OPERATIONS_URL ?? "http://127.0.0.1:3000";
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(baseURL)) throw new Error("The real-data console must run on loopback.");

export default defineConfig({
  testDir: "./e2e",
  testMatch: "operations.real.spec.ts",
  outputDir: join(homedir(), "AeroNexus-Confidential", "logs", "product", `browser-${randomUUID()}`),
  timeout: 45_000,
  workers: 1,
  reporter: "list",
  use: {
    baseURL, trace: "off", screenshot: "off", video: "off", serviceWorkers: "block",
    launchOptions: {
      executablePath: process.env.OCC_CHROMIUM_EXECUTABLE,
      args: ["--disable-background-networking", "--disable-gpu", "--disable-extensions", "--renderer-process-limit=1"],
    },
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } },
    { name: "phone", use: { ...devices["Pixel 7"] } },
  ],
});
