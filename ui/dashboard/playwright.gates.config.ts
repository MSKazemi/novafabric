import { defineConfig, devices } from '@playwright/test';

// The real-browser gate (issue #261): the `browser-gates` job of
// .github/workflows/ci.yml, so a red gate blocks a release like every other
// ci.yml job. It runs the specs in `testMatch` below (#261 budgets, #280
// keyboard journeys, and the first batch of the older e2e specs, #400).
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
  testMatch: [
    'browser-budget.spec.ts',
    'proof-status.spec.ts',
    'keyboard-journeys.spec.ts',
    // #400, first batch: accessibility (axe), Runs list, shell. Not yet
    // dashboard-sidebar.spec.ts: its hover-hint test fails on the current UI
    // (the `g <key>` hint overlaps every row's badge), which is a layout fix of
    // its own; add the spec here with that fix.
    'a11y.spec.ts',
    'dashboard-a11y.spec.ts',
    'dashboard-runs.spec.ts',
    'dashboard-shell.spec.ts',
  ],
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
