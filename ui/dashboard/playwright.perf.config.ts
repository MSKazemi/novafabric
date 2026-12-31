import { defineConfig } from '@playwright/test';
import live from './playwright.live.config';

// Dashboard performance measurement on a REAL `nova serve` (tests/live/dashboard-perf.spec.ts).
// The live suite's setup with one spec and room for its run time. No CI job runs it: its
// numbers are wall-clock times of one machine, printed and never compared with a pass mark.
//
//   npm run test:perf        # after `npm run build:dashboard`, on a machine doing nothing else
export default defineConfig({
  ...live,
  testIgnore: [],
  testMatch: 'dashboard-perf.spec.ts',
  // Emptied by Playwright at the start of a run; the report is written here.
  outputDir: './test-results/perf',
  timeout: 45 * 60_000,
  // A trace records every frame and request of the page and would be measured with it.
  // A click or a read that waits for something that is not there fails here, not after 45 minutes.
  use: { trace: 'off', actionTimeout: 2 * 60_000 },
  // `list` prints the report; the `github` reporter of a CI environment does not.
  reporter: 'list',
});
