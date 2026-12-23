/**
 * Issue #270 (first slice) — aligned A/B comparison in the Diff tab.
 *
 * A deep link with two run ids auto-runs the diff; the aligned view lists the
 * server's model/tool-call pairs with verdicts in words, highlights the first
 * divergent pair, reaches it from the keyboard, and shows the equivalent
 * `nova diff` command. A record id opens that run's event, and Back returns to
 * the comparison.
 */
import { test, expect } from '@playwright/test';
import { mockApi, gotoDashboard } from './fixtures/dashboard';

const ZERO = { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } };

const DIFF = {
  run_a_id: 'run-001',
  run_b_id: 'run-002',
  report: {
    run_a_id: 'run-001',
    run_b_id: 'run-002',
    env_changes: [],
    model_call_pairs: [
      { changed: false, model_call_id_a: 'MC-1', model_call_id_b: 'MC-1' },
      { changed: true, response_changed: true, model_call_id_a: 'MC-2', model_call_id_b: 'MC-2' },
      { added: true, model_call_id_b: 'MC-3' },
    ],
    tool_call_pairs: [{ removed: true, tool_name: 'fetch', tool_call_id_a: 'TC-1' }],
    output_changes: [],
    skipped_malformed_lines: ZERO,
    first_divergence: {
      index: 1, index_a: 1, index_b: 1, stream: 'model_calls', event_type: 'model_call',
      reason: 'changed', aspects: ['response'], record_id_a: 'MC-2', record_id_b: 'MC-2',
      timeline: 'per_stream',
    },
  },
  summary: { changed: 1, added: 1, removed: 1 },
  sections: { model_calls: { aligned: 2, changed: 1, added: 1, removed: 0 } },
  has_changes: true,
  skipped_malformed_lines: ZERO,
};

test('a two-run deep link shows the aligned comparison with the first divergence', async ({ page }) => {
  await mockApi(page, { '/api/diff': { body: DIFF } });
  await gotoDashboard(page, 'run_a=run-001&run_b=run-002');

  const view = page.getByTestId('aligned-diff');
  await expect(view.getByRole('heading', { name: 'Aligned comparison' })).toBeVisible();
  await expect(view.getByText('Step 1: model call changed (response)')).toBeVisible();

  const models = view.getByRole('table', { name: /Model calls/ });
  const first = models.locator('tr[aria-current="step"]');
  await expect(first).toHaveCount(1);
  await expect(first).toContainText('First divergence');
  await expect(first).toContainText('MC-2');
  await expect(models.getByText('Added in B')).toBeVisible();
  await expect(view.getByRole('table', { name: /Tool calls/ }).getByText('Removed in B')).toBeVisible();

  // Keyboard: the jump button moves focus onto the highlighted row.
  const jump = view.getByRole('button', { name: 'Go to first divergence' });
  await jump.focus();
  await page.keyboard.press('Enter');
  await expect(first).toBeFocused();

  await expect(view.getByText('nova diff run-001 run-002', { exact: true })).toBeVisible();
  await expect(view.getByRole('button', { name: 'Copy CLI command: nova diff run-001 run-002' })).toBeVisible();
});

test('a record id opens that event of that run, and Back returns to the comparison', async ({ page }) => {
  const capsule = {
    run_id: 'run-002',
    manifest: { run_id: 'run-002', status: 'success' },
    model_calls: ['MC-1', 'MC-2', 'MC-3'].map((id) => ({ model_call_id: id, 'gen_ai.request.model': 'model-x', status: 'success' })),
    tool_calls: [],
    trace: [],
  };
  await mockApi(page, { '/api/diff': { body: DIFF }, '/api/runs/run-002': { body: capsule } });
  await gotoDashboard(page, 'tab=diff&run_a=run-001&run_b=run-002');

  const view = page.getByTestId('aligned-diff');
  await view.getByRole('group', { name: 'First divergence' })
    .getByRole('link', { name: 'MC-2: open in the events of run B' })
    .click();
  await expect(page).toHaveURL(/tab=runs/);
  await expect(page).toHaveURL(/run=run-002/);
  await expect(page).toHaveURL(/event=model(%3A|:)MC-2/);
  await expect(page).not.toHaveURL(/run_a=/);
  const events = page.getByRole('listbox', { name: 'Run events in recorded order' });
  await expect(events.getByRole('option', { selected: true })).toBeVisible();
  await expect(page.getByTestId('event-missing')).toHaveCount(0);

  await page.goBack();
  await expect(page).toHaveURL(/run_a=run-001/);
  await expect(page.getByTestId('aligned-diff').getByText('Step 1: model call changed (response)')).toBeVisible();
});

test('an older server without first_divergence shows "not derivable", never identical', async ({ page }) => {
  const { first_divergence: _fd, ...report } = DIFF.report;
  await mockApi(page, { '/api/diff': { body: { ...DIFF, report } } });
  await gotoDashboard(page, 'run_a=run-001&run_b=run-002');

  const view = page.getByTestId('aligned-diff');
  await expect(view.getByRole('heading', { name: 'Aligned comparison' })).toBeVisible();
  await expect(view.getByText(/Not derivable\./)).toBeVisible();
  await expect(view.getByText('The runs differ.')).toBeVisible();
  await expect(view.getByText(/No differences/)).toHaveCount(0);
});

test('a 5,000-pair trace mounts a few rows, hides unchanged runs openly and keeps every difference reachable', async ({ page }) => {
  const total = 5000;
  const pairs = Array.from({ length: total }, (_, i) => {
    const id = `MC-${i}`;
    if (i === 2) return { changed: true, response_changed: true, model_call_id_a: id, model_call_id_b: id };
    if (i === 2500) return { added: true, model_call_id_b: id };
    if (i === total - 1) return { removed: true, model_call_id_a: id };
    return { changed: false, model_call_id_a: id, model_call_id_b: id };
  });
  const body = {
    ...DIFF,
    report: { ...DIFF.report, model_call_pairs: pairs, tool_call_pairs: [] },
    summary: { changed: 1, added: 1, removed: 1 },
  };
  await mockApi(page, { '/api/diff': { body } });
  await gotoDashboard(page, 'run_a=run-001&run_b=run-002');

  const view = page.getByTestId('aligned-diff');
  const models = view.getByRole('table', { name: /Model calls/ });
  // The caption counts every pair; only a handful of rows are mounted.
  await expect(models.getByText(/5000 aligned pairs: 1 changed, 1 added, 1 removed, 4997 unchanged/)).toBeVisible();
  expect(await models.locator('tbody tr[data-verdict]').count()).toBeLessThan(20);
  await expect(models.locator('tr[aria-current="step"]')).toContainText('MC-2');

  // The hidden runs say what they hide, and a click opens a bounded chunk.
  const gap = models.getByRole('button', { name: /hidden unchanged pairs \(#3 to #2499\)/ });
  await expect(gap).toBeVisible();
  const before = await models.locator('tbody tr[data-verdict]').count();
  await gap.click();
  expect(await models.locator('tbody tr[data-verdict]').count()).toBe(before + 200);

  // Next difference still reaches all three, including the one after a hidden run.
  const next = view.getByRole('button', { name: 'Next difference' });
  await next.click();
  await next.click();
  await next.click();
  await expect(models.locator('tr[data-verdict="removed"]')).toBeFocused();
});
