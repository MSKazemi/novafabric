import { defineConfig, devices } from '@playwright/test';

// The real-browser gate (issue #261): tests/e2e/browser-budget.spec.ts,
// tests/e2e/proof-status.spec.ts and tests/e2e/keyboard-journeys.spec.ts (#280),
// run by .github/workflows/dashboard-browser.yml.
// Separate from playwright.config.ts so the other e2e users keep their setup.
//
// It serves the ALREADY BUILT dist/ (run `npm run build` first) with
// `astro preview`, bound explicitly to 127.0.0.1: a bare `astro preview` listens
// on `localhost`, which can resolve to ::1 only, and then the 127.0.0.1 URL
// below never answers (the first CI run timed out exactly like that).
// `--ignore-lock` keeps the server in the foreground and owned by Playwright even
// when Astro would otherwise move it to a background process.
const PORT = Number(process.env.PW_PORT ?? 4329);

export default defineConfig({
  testDir: './tests/e2e',
  testMatch: ['browser-budget.spec.ts', 'proof-status.spec.ts', 'keyboard-journeys.spec.ts'],
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [['github'], ['list']] : 'list',
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    trace: 'retain-on-failure',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
  webServer: {
    command: `npx astro preview --host 127.0.0.1 --port ${PORT} --ignore-lock`,
    url: `http://127.0.0.1:${PORT}/dashboard/`,
    reuseExistingServer: false,
    timeout: 120_000,
    stdout: 'pipe',
    stderr: 'pipe',
  },
});
