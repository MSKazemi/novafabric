import { defineConfig, devices } from '@playwright/test';

// Live smoke suite: drives a REAL `nova serve` (booted by tests/live/serve-fixture.ts on a
// free port, over a throwaway NOVAFABRIC_HOME). Separate from playwright.config.ts, whose
// tests/e2e specs use canned API responses against the static preview build.
//
//   npm run test:live            # skips (does not fail) when no browser / no novafabric
//   PW_CHANNEL=chrome npm run test:live   # use an installed Chrome
//
// CI: a step of the `browser-gates` job in .github/workflows/ci.yml, with
// NOVA_E2E_REQUIRED=1 so it fails instead of skipping.
export default defineConfig({
  testDir: './tests/live',
  // Measurements and evidence, not checks, and long: they have configs of their own
  // (playwright.perf.config.ts, playwright.audit.config.ts).
  testIgnore: ['**/dashboard-perf.spec.ts', '**/dashboard-audit.spec.ts'],
  // Its own subdirectory: Playwright empties outputDir at the start of a run,
  // and in CI this runs after the browser gates, whose budget measurements in
  // test-results/ the job summary and artifact still need.
  outputDir: './test-results/live',
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: process.env.CI ? 'github' : 'list',
  use: { trace: 'retain-on-failure' },
  projects: [
    {
      name: 'chromium',
      use: {
        ...devices['Desktop Chrome'],
        ...(process.env.PW_CHANNEL ? { channel: process.env.PW_CHANNEL } : {}),
      },
    },
  ],
});
