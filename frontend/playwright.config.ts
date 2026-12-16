import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  // .pw.ts keeps vitest (which globs *.spec.ts / *.test.ts) from collecting
  // these Playwright-only specs during `npm test`.
  testMatch: "**/*.pw.ts",
  timeout: 60_000,
  retries: process.env.CI ? 1 : 0,
  use: {
    baseURL: process.env.PLAYWRIGHT_BASE_URL || "http://127.0.0.1:8010",
    viewport: { width: 1280, height: 800 },
    headless: true,
  },
});
