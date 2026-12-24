/**
 * Issue #270 — the Diff tab keeps run A and run B in the URL (ids only, never a
 * token), restores them on load, and Back/Forward move between pairs.
 */
import { test, expect, type Page } from '@playwright/test';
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

/**
 * `/api/diff` answered per query, as the server would: a 403 when either run is
 * `denied`, otherwise an empty diff of exactly the pair asked for, so the shown
 * `nova diff <a> <b>` command tells which pair a report belongs to.
 */
async function mockDiffPerPair(page: Page, denied: string | null = null) {
  await page.route((url) => url.pathname === '/api/diff', (route) => {
    const q = new URL(route.request().url()).searchParams;
    const runA = q.get('run_a') ?? '';
    const runB = q.get('run_b') ?? '';
    if (denied !== null && (runA === denied || runB === denied)) {
      return route.fulfill({
        status: 403,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'run belongs to another tenant' }),
      });
    }
    return route.fulfill({ contentType: 'application/json', body: JSON.stringify(diffBody(runA, runB)) });
  });
}

const cliFor = (page: Page, runA: string, runB: string) =>
  page.getByRole('button', { name: `Copy command: nova diff ${runA} ${runB}`, exact: true });

test('an N-run comparison with one refused run marks only that run as refused, with no verdict for it', async ({ page }) => {
  await mockApi(page);
  // Registered after mockApi, so it answers /api/diff.
  await mockDiffPerPair(page, 'run-003');
  await gotoDashboard(page, 'run_ids=run-001,run-002,run-003');

  const refused = page.getByRole('button', { name: /vs\s*run-003…/ });
  const allowed = page.getByRole('button', { name: /vs\s*run-002…/ });
  await expect(refused).toContainText('error');
  await expect(refused.locator('[data-verdict]')).toHaveCount(0);
  // The other run's comparison still completes and carries the server's verdict.
  await expect(allowed.locator('[data-verdict]')).toHaveCount(1);
  await expect(allowed).not.toContainText('error');

  // Exactly one refusal, for the refused run: its card shows the refusal, not an empty diff.
  await expect(page.getByText(/^Error: Access refused \(run belongs to another tenant\)/)).toHaveCount(1);
});

test('Back and Forward restore the pair and never leave the other pair\'s report on screen', async ({ page }) => {
  await mockApi(page);
  await mockDiffPerPair(page);
  await gotoDashboard(page, 'tab=diff&run_a=run-001&run_b=run-002');
  await expect(cliFor(page, 'run-001', 'run-002')).toBeVisible();

  // Swap with a report on screen re-runs the comparison the other way round.
  await page.getByRole('button', { name: 'Swap run A and run B' }).click();
  await expect(cliFor(page, 'run-002', 'run-001')).toBeVisible();

  await page.goBack();
  await expect(page.getByLabel('Run A', { exact: true })).toHaveValue('run-001');
  await expect(page.getByLabel('Run B', { exact: true })).toHaveValue('run-002');
  // The swapped pair's report is gone; nothing is shown under the restored labels until it is re-run.
  await expect(cliFor(page, 'run-002', 'run-001')).toHaveCount(0);
  await expect(page.getByTestId('aligned-diff')).toHaveCount(0);
  // Scoped to the pair form: the sidebar's Diff tab carries the same name.
  const form = page.locator('form').filter({ has: page.getByLabel('Run A', { exact: true }) });
  await form.getByRole('button', { name: 'Diff', exact: true }).click();
  await expect(cliFor(page, 'run-001', 'run-002')).toBeVisible();

  await page.goForward();
  await expect(page.getByLabel('Run A', { exact: true })).toHaveValue('run-002');
  await expect(page.getByLabel('Run B', { exact: true })).toHaveValue('run-001');
  await expect(cliFor(page, 'run-001', 'run-002')).toHaveCount(0);
});

test('swapping writes the run ids to the URL query', async ({ page }) => {
  await mockApi(page, { '/api/diff': { body: diffBody('run-001', 'run-002') } });
  await gotoDashboard(page, 'tab=diff&run_a=run-001&run_b=run-002');
  // The pair in the link is compared at once, and Swap is off meanwhile: a click just then is lost.
  await expect(cliFor(page, 'run-001', 'run-002')).toBeVisible();
  await page.getByRole('button', { name: 'Swap run A and run B' }).click();

  // The query is written after the click, not during it: wait for it instead of reading it at once.
  await expect(page).toHaveURL(/[?&]run_a=run-002(&|$)/);
  await expect(page).toHaveURL(/[?&]run_b=run-001(&|$)/);
  const params = new URL(page.url()).searchParams;
  expect(params.get('run_a')).toBe('run-002');
  expect(params.get('run_b')).toBe('run-001');
});

test('coming back to the tab asks the server again; web storage holds the run ids only', async ({ page }) => {
  let diffCalls = 0;
  let refuse = false;
  const content = 'PROMPT-CONTENT-7f3a';
  await mockApi(page);
  // Registered after mockApi, so these answer the two requests the Diff tab makes.
  await page.route((url) => url.pathname === '/api/diff', (route) => {
    diffCalls += 1;
    return refuse
      ? route.fulfill({ status: 403, contentType: 'application/json', body: JSON.stringify({ detail: 'run belongs to another tenant' }) })
      : route.fulfill({ contentType: 'application/json', body: JSON.stringify(diffBody('run-001', 'run-002')) });
  });
  await page.route((url) => /^\/api\/runs\/run-00[12]$/.test(url.pathname), (route) => route.fulfill({
    contentType: 'application/json',
    body: JSON.stringify({
      run_id: 'run-001', trace: [], tool_calls: [],
      model_calls: [{ model_call_id: 'MC-1', 'gen_ai.request.messages': [{ role: 'user', content }] }],
    }),
  }));
  await gotoDashboard(page, 'tab=diff&run_a=run-001&run_b=run-002');
  await expect(cliFor(page, 'run-001', 'run-002')).toBeVisible();

  const stored = await page.evaluate(() => JSON.stringify({ ...sessionStorage }));
  expect(stored).not.toContain(content);
  expect(await page.evaluate(() => JSON.parse(sessionStorage.getItem('nova_diff_last') ?? 'null')))
    .toEqual({ fromId: 'run-001', toId: 'run-002' });
  expect(page.url()).not.toContain(content);

  // Leave the tab, lose access, come back: the refusal is shown, not the earlier report.
  const before = diffCalls;
  await gotoDashboard(page, 'tab=home');
  refuse = true;
  await gotoDashboard(page, 'tab=diff');
  await expect(
    page.getByRole('alert').filter({ hasText: 'Access refused (run belongs to another tenant)' }),
  ).toBeVisible();
  expect(diffCalls).toBeGreaterThan(before);
  await expect(page.getByTestId('aligned-diff')).toHaveCount(0);
  await expect(page.getByText('Trace comparison')).toHaveCount(0);
});

test('a several-run address shows the table; opening a pair is a history entry Back undoes', async ({ page }) => {
  await mockApi(page);
  await mockDiffPerPair(page);
  await gotoDashboard(page, 'run_ids=run-001,run-002,run-003');
  const table = page.getByRole('region', { name: 'Aligned comparison of 3 runs' });
  await expect(table).toBeVisible();
  await expect(page).not.toHaveURL(/run_a=/);

  await table.getByRole('button', { name: 'Open pair: baseline and run 3' }).click();
  await expect(cliFor(page, 'run-001', 'run-003')).toBeVisible();
  await expect(page).toHaveURL(/run_a=run-001&run_b=run-003/);
  await expect(page).not.toHaveURL(/run_ids=/);

  await page.goBack();
  await expect(page).toHaveURL(/run_ids=/);
  await expect(table).toBeVisible();
  await expect(page.getByTestId('aligned-diff')).toHaveCount(0);

  await page.reload();
  await expect(table).toBeVisible();
});

test('Back from an event returns to the several-run table, not to an earlier pair', async ({ page }) => {
  await mockApi(page, {
    '/api/diff': {
      body: {
        has_changes: true,
        report: {
          env_changes: [], output_changes: [], tool_call_pairs: [],
          model_call_pairs: [{ changed: true, response_changed: true, model_call_id_a: 'MC-1', model_call_id_b: 'MC-1' }],
          first_divergence: {
            index: 0, index_a: 0, index_b: 0, stream: 'model_calls', event_type: 'model_call',
            reason: 'changed', aspects: ['response'], record_id_a: 'MC-1', record_id_b: 'MC-1', timeline: 'per_stream',
          },
        },
      },
    },
  });
  // A pair compared earlier in this session.
  await page.addInitScript(() => sessionStorage.setItem('nova_diff_last', JSON.stringify({ fromId: 'run-004', toId: 'run-005' })));
  await gotoDashboard(page, 'run_ids=run-001,run-002,run-003');
  const table = page.getByRole('region', { name: 'Aligned comparison of 3 runs' });
  await table.getByRole('link', { name: 'MC-1: open in the events of run 2' }).click();
  await expect(page).toHaveURL(/run=run-002/);

  await page.goBack();
  await expect(table).toBeVisible();
  await expect(page).toHaveURL(/run_ids=/);
  await expect(page).not.toHaveURL(/run_a=/);
  await expect(page.getByTestId('aligned-diff')).toHaveCount(0);
});
