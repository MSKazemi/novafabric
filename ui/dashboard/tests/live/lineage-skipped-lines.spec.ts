/**
 * A real `nova serve` over a capsule whose lineage file has a line it cannot read:
 * the run's Lineage view says how many lines the answer left out.
 */
import { appendFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { test, expect } from '@playwright/test';
import { seedConnection, skipReason, startServer, type LiveServer } from './serve-fixture';

const reason = skipReason();
if (reason !== null && process.env.NOVA_E2E_REQUIRED === '1') {
  throw new Error(`live nova serve smoke is required here but cannot run: ${reason}`);
}

test.describe('skipped lineage lines', () => {
  test.skip(reason !== null, reason ?? '');

  let server: LiveServer | undefined;
  let runId = '';

  test.beforeAll(async ({}, testInfo) => {
    server = await startServer(1, { logFile: join(testInfo.project.outputDir, 'nova-serve-lineage.log') });
    const capsules = join(server.home, 'capsules');
    [runId] = readdirSync(capsules).filter((name) => !name.startsWith('.'));
    appendFileSync(join(capsules, runId, 'lineage.jsonl'), 'this is not a lineage record\n');
  });
  test.afterAll(async () => {
    await server?.stop();
  });

  test('the Lineage view of a run says one line was not shown', async ({ page }) => {
    await seedConnection(page, server!);
    await page.goto(`${server!.base}/dashboard?tab=runs&run=${encodeURIComponent(runId)}`);
    await page.getByLabel('Run detail view').getByText('Lineage', { exact: true }).click();
    await expect(page.getByText('1 lineage line was not shown (over 1 MB, or not a readable record).').first()).toBeVisible();
  });
});
