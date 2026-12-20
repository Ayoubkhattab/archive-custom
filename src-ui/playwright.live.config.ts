import { defineConfig, devices } from '@playwright/test'

/**
 * Tests against a running server, unlike those in e2e/, which replay recorded
 * answers. They create and delete folders: use a server made for testing.
 *
 *   E2E_URL=http://localhost:8000 E2E_USER=admin E2E_PASSWORD=... \
 *     pnpm exec playwright test --config playwright.live.config.ts
 */
export default defineConfig({
  testDir: './e2e-live',
  // Processing a document takes a while.
  timeout: 180_000,
  expect: { timeout: 20_000 },
  workers: 1,
  reporter: 'list',
  use: {
    baseURL: process.env.E2E_URL ?? 'http://localhost:8000',
    // E.g. "msedge", to use an installed browser.
    channel: process.env.E2E_CHANNEL,
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
})
