/**
 * Issue #270 — the Diff tab keeps run A and run B in the URL (ids only, never a
 * token), restores them on load, and Back/Forward move between pairs.
 */
import { test, expect } from '@playwright/test';
import { mockApi, gotoDashboard } from './fixtures/dashboard';

const ZERO = { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } };

function diffBody(a: string, b: string) {
  return {
    run_a_id: a,
    run_b_id: b,
    report: {
      run_a_id: a, run_b_id: b, env_changes: [], model_call_pairs: [],
      tool_call_pairs: [], output_changes: [], skipped_malformed_lines: ZERO,
    },
    summary: { changed: 0, added: 0, removed: 0 },
    sections: {},
    has_changes: false,
    skipped_malformed_lines: ZERO,
  };
}

test('the A/B pair is restored from the URL and shown in the fields', async ({ page }) => {
  await mockApi(page, { '/api/diff': { body: diffBody('run-001', 'run-002') } });
  await gotoDashboard(page, 'tab=diff&run_a=run-001&run_b=run-002');

  await expect(page.getByLabel('Run A', { exact: true })).toHaveValue('run-001');
  await expect(page.getByLabel('Run B', { exact: true })).toHaveValue('run-002');
});

test('swap is a history entry: Back restores the earlier pair, Forward the swapped one', async ({ page }) => {
  await mockApi(page, { '/api/diff': { body: diffBody('run-001', 'run-002') } });
  await gotoDashboard(page, 'tab=diff&run_a=run-001&run_b=run-002');
  await expect(page.getByLabel('Run A', { exact: true })).toHaveValue('run-001');

  await page.getByRole('button', { name: 'Swap run A and run B' }).click();
  await expect(page.getByLabel('Run A', { exact: true })).toHaveValue('run-002');
  await expect(page.getByLabel('Run B', { exact: true })).toHaveValue('run-001');
  await expect(page).toHaveURL(/run_a=run-002/);
  await expect(page).toHaveURL(/run_b=run-001/);

  await page.goBack();
  await expect(page.getByLabel('Run A', { exact: true })).toHaveValue('run-001');
  await expect(page.getByLabel('Run B', { exact: true })).toHaveValue('run-002');
  await expect(page).toHaveURL(/run_a=run-001/);

  await page.goForward();
  await expect(page.getByLabel('Run A', { exact: true })).toHaveValue('run-002');
  await expect(page.getByLabel('Run B', { exact: true })).toHaveValue('run-001');
});

test('a refused comparison (403 on /api/diff) reads "Access refused", never an empty or identical diff', async ({ page }) => {
  await mockApi(page, { '/api/diff': { status: 403, body: { detail: 'run belongs to another tenant' } } });
  await gotoDashboard(page, 'run_a=run-001&run_b=run-002');

  await expect(page.getByLabel('Run A', { exact: true })).toHaveValue('run-001');
  await expect(
    page.getByRole('alert').filter({ hasText: 'Access refused (run belongs to another tenant)' }),
  ).toBeVisible();
  await expect(page.getByTestId('aligned-diff')).toHaveCount(0);
  await expect(page.locator('[data-verdict]')).toHaveCount(0);
  await expect(page.getByText(/no differences|identical/i)).toHaveCount(0);
});

test('swapping writes the run ids to the URL query', async ({ page }) => {
  await mockApi(page, { '/api/diff': { body: diffBody('run-001', 'run-002') } });
  await gotoDashboard(page, 'tab=diff&run_a=run-001&run_b=run-002');
  await page.getByRole('button', { name: 'Swap run A and run B' }).click();

  const params = new URL(page.url()).searchParams;
  expect(params.get('run_a')).toBe('run-002');
  expect(params.get('run_b')).toBe('run-001');
});
