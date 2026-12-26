import { defineConfig, devices } from '@playwright/test';

/**
 * Picture comparison of the console shell and five main views: `npm run test:pictures`.
 *
 * Not part of the `browser-gates` job yet. A picture depends on the machine that draws it (the
 * Chromium build of the pinned Playwright, and the system fonts behind the bundled ones), so the
 * committed pictures are those of Linux (Ubuntu 24.04). How to change one: docs/dashboard.md,
 * "Picture tests".
 *
 * Serves the ALREADY BUILT dist/ (`npm run build:dashboard` first).
 */
// The sidebar prints the server's origin, so the port is part of every picture: it is fixed.
const PORT = 4331;

export default defineConfig({
  testDir: './tests/pictures',
  snapshotPathTemplate: '{testDir}/baseline/{arg}{ext}',
  timeout: 60_000,
  expect: {
    timeout: 10_000,
    // No pixel may differ. A change of a picture is made on purpose, never allowed for.
    toHaveScreenshot: { animations: 'disabled', caret: 'hide', scale: 'css', maxDiffPixels: 0 },
  },
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  // No retry: a picture that needs one is not stable.
  retries: 0,
  reporter: 'list',
  use: {
    ...devices['Desktop Chrome'],
    baseURL: `http://127.0.0.1:${PORT}`,
    deviceScaleFactor: 1,
    locale: 'en-US',
    timezoneId: 'UTC',
    reducedMotion: 'reduce',
    launchOptions: { args: ['--font-render-hinting=none', '--disable-lcd-antialiasing'] },
  },
  webServer: {
    command: `npx astro preview --host 127.0.0.1 --port ${PORT} --ignore-lock`,
    url: `http://127.0.0.1:${PORT}/dashboard/`,
    reuseExistingServer: false,
    timeout: 120_000,
  },
});
