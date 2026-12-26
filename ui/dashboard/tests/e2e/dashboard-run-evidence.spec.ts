/**
 * Evidence → Evidence of a run: the main task ("can I hand this run's evidence to a reviewer?")
 * with the keyboard only and no write, what the task costs in actions and time, and the screen at
 * 1440 and 390 px in both themes (axe, no sideways scroll, a picture of each in the report).
 *
 * The "main task" test also runs on a build without the screen, so the numbers before and after
 * come from one script.
 */
import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';
import { gotoDashboard, mockApi, revealTab, tabButton } from './fixtures/dashboard';
import { expectVisibleStop, readFocus, tabTo } from './fixtures/keyboard';

const RUN = 'run-001';

const VERIFY = {
  sealed: true, configured: false, capsule_id: 'c0ffee', valid: true, errors: [],
  signature_ok: true, pae_encoding: 'dsse-v1', signing_intent: null, signing_intent_status: 'signed',
  timestamp_ok: null, timestamp_present: false, timestamp_strict: false, timestamp_trust: 'absent',
  log_integrity_ok: true, log_inclusion: 'carried-proof', sealer_log: 'no-log', log_notes: [],
  capsule_binding_ok: true, capsule_id_ok: true, manifest_file: 'capsule.yaml',
  manifest_present: true, manifest_ok: true, unsealed_manifests: [], unsealed_refs: [],
  evidence_digests_present: true, evidence_digests_ok: true, binding_errors: [],
  identity_trust: 'self-asserted', signer_subject: 'CN=sealer', not_covered_by_seal: [],
};

const ROUTES = {
  [`/api/runs/${RUN}`]: {
    body: {
      run_id: RUN, capsule_path: `/capsules/${RUN}`, manifest: { run_id: RUN, status: 'completed' },
      trace: [], model_calls: [], transport_model_calls: [], tool_calls: [], lineage: [], assets: [],
      inputs: [], outputs: [],
    },
  },
  [`/api/runs/${RUN}/verify`]: { body: VERIFY },
  [`/api/evidence/completeness/${RUN}`]: {
    body: {
      ok: true, run_id: RUN,
      assertion: {
        run_id: RUN, capture_level: 'L2', event_counts: { 'model-calls.jsonl': 3, 'tool-calls.jsonl': 1 },
        dropped_counts: {}, unreadable_counts: {},
      },
    },
  },
  '/api/evidence': {
    body: {
      bundles: [{ bundle_id: 'run-001', run_id: RUN, timestamp: '2026-07-28T08:00:00Z', size_bytes: 4096, verified: true, run_ids: [RUN] }],
      count: 1, total: 1,
    },
  },
  '/api/evidence/run-001/verify': {
    body: {
      bundle_id: 'run-001', run_id: RUN, valid: true, signature_ok: true, timestamp_ok: null,
      log_integrity_ok: null, seal_available: false, errors: [], signer_trust: 'unanchored',
      signer_fingerprints: ['sha256:3b1f9c'], members_signed: true, unsigned_members: [],
    },
  },
};

function writes(page: Page): string[] {
  const posted: string[] = [];
  page.on('request', (r) => {
    const { pathname } = new URL(r.url());
    if (pathname.startsWith('/api/') && r.method() !== 'GET') posted.push(pathname);
  });
  return posted;
}

test('keyboard only: from the palette to the answer, with no write', async ({ page }) => {
  await mockApi(page, ROUTES);
  await gotoDashboard(page);
  const posted = writes(page);

  // The palette returns focus to where it was opened from. Open it from a control: opened from a
  // freshly loaded page it returns to nothing, which is the shell's behaviour, not this screen's.
  await page.keyboard.press('Tab');
  await page.keyboard.press('Control+k');
  const palette = page.getByRole('dialog', { name: 'Command palette' });
  await expect(palette.getByRole('combobox', { name: 'Search commands' })).toBeFocused();
  await page.keyboard.type('Evidence');
  await expect(palette.getByRole('option', { selected: true })).toContainText('Evidence');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading', { name: 'Evidence of a run' })).toBeVisible();

  await tabTo(page, page.getByRole('textbox', { name: 'Run ID' }), 'evidence: Run ID');
  await page.keyboard.type(RUN);
  await page.keyboard.press('Enter');

  const result = page.getByTestId('run-evidence-result');
  await expect(result).toContainText('the signer is not trusted');
  await expect(result).toContainText('Does not prove:');

  const checks = page.getByRole('list', { name: 'Checks', exact: true });
  const completeness = checks.getByRole('button', { name: /Completeness/ });
  await tabTo(page, completeness, 'evidence: Completeness check');
  expectVisibleStop(await readFocus(page), 'evidence: Completeness check');
  await page.keyboard.press('Enter');
  await expect(completeness).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByTestId('run-evidence-detail')).toContainText('4 records counted');

  const custody = page.locator('summary', { hasText: 'For a court: custody' });
  await tabTo(page, custody, 'evidence: custody commands');
  await page.keyboard.press('Enter');
  await expect(page.getByText(`nova evidence bind-custody ${RUN} --key`, { exact: false })).toBeVisible();

  expect(posted.sort()).toEqual(['/api/evidence/run-001/verify', '/api/runs/run-001/verify']);
});

test('main task: the actions and time to the answer', async ({ page }, testInfo) => {
  await mockApi(page, ROUTES);
  await gotoDashboard(page, 'tab=evidence');
  const field = page.getByRole('textbox', { name: 'Run ID' });
  await expect(field).toBeVisible();
  let actions = 0;
  const act = async (step: () => Promise<unknown>) => { actions += 1; await step(); };
  const started = Date.now();

  await act(() => field.fill(RUN));
  const one = page.getByRole('button', { name: 'Check this run' });
  const journey = (await one.count()) ? 'one screen' : 'before the screen';
  if (journey === 'one screen') {
    await act(() => one.click());
    await expect(page.getByTestId('run-evidence-result')).toContainText('Does not prove:');
    await expect(page.getByRole('list', { name: 'Checks', exact: true })).toContainText('Signer not pinned');
  } else {
    // Completeness here, the bundle in the list above, and the seal in the Runs view.
    await act(() => page.getByRole('button', { name: 'Completeness', exact: true }).click());
    await expect(page.getByText('"capture_level"', { exact: false })).toBeVisible();
    await act(() => page.getByRole('button', { name: 'Verify', exact: true }).click());
    await expect(page.getByText('signer unanchored', { exact: false }).first()).toBeVisible();
    await revealTab(page, 'Runs');
    await act(() => tabButton(page, 'Runs').click());
    await act(() => page.getByRole('button', { name: /python job_1\.py/ }).click());
    const views = page.getByRole('tablist', { name: 'Run detail view' });
    await act(() => views.getByRole('tab', { name: 'Integrity' }).click());
    await act(() => page.getByRole('button', { name: 'Verify seal' }).click());
    await expect(page.getByTestId('trust-verdict')).toBeVisible();
  }

  const measured = { journey, actions, scriptedMs: Date.now() - started };
  console.log(`[run-evidence] ${JSON.stringify(measured)}`);
  await testInfo.attach('measure', { body: JSON.stringify(measured), contentType: 'application/json' });
});

for (const theme of ['dark', 'light'] as const) {
  for (const width of [1440, 390]) {
    test(`the screen at ${width} px, ${theme}`, async ({ page }, testInfo) => {
      await page.setViewportSize({ width, height: width > 400 ? 1100 : 844 });
      await page.addInitScript((t) => {
        try { localStorage.setItem('novafabric.theme', t); } catch { /* storage unavailable */ }
      }, theme);
      await mockApi(page, ROUTES);
      await gotoDashboard(page, `tab=evidence&run=${RUN}`);
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      await page.getByRole('button', { name: 'Check this run' }).click();
      await expect(page.getByTestId('trust-checks')).toBeVisible();

      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      expect(overflow).toBeLessThanOrEqual(0);
      const screen = page.getByRole('region', { name: 'Evidence of a run' });
      const found = await new AxeBuilder({ page }).include('section[aria-labelledby="run-evidence-title"]').analyze();
      expect(found.violations).toEqual([]);
      // The view scrolls inside the shell: a window as tall as the screen gets all of it in the picture.
      const box = (await screen.boundingBox())!;
      await page.setViewportSize({ width, height: Math.ceil(box.height) + 240 });
      await testInfo.attach(`evidence-${width}-${theme}`, { body: await screen.screenshot(), contentType: 'image/png' });
    });
  }
}
