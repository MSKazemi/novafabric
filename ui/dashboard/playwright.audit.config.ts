import { defineConfig } from '@playwright/test';
import perf from './playwright.perf.config';

// The evidence for a review of the dashboard, in one run on a REAL `nova serve`: pictures, axe
// findings and parity (tests/live/dashboard-audit.spec.ts), then the speed measurement
// (tests/live/dashboard-perf.spec.ts), then the index (tests/live/audit-index.ts), which is
// written whatever failed before it. No CI job runs it.
//
//   npm run test:audit       # after `npm run build:dashboard`, on a machine doing nothing else
//   NOVA_AUDIT_PERF=0 npm run test:audit      # without the speed measurement
//
// The result is test-results/audit/, which git ignores: it is evidence for the reviewers and
// is not published.
const OUT = './test-results/audit';

export default defineConfig({
  ...perf,
  testMatch: undefined,
  outputDir: OUT,
  globalTeardown: './tests/live/audit-index.ts',
  projects: [
    { name: 'audit', testMatch: 'dashboard-audit.spec.ts', outputDir: `${OUT}/views` },
    ...(process.env.NOVA_AUDIT_PERF === '0' ? [] : [{ name: 'perf', testMatch: 'dashboard-perf.spec.ts', outputDir: `${OUT}/perf` }]),
  ],
});
