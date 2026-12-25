/**
 * Keyboard-only journeys through the embedded dashboard (issue #280), run by
 * the real-browser gate (`playwright.gates.config.ts`, Chromium) against the
 * same mocked server as the other gate specs.
 *
 * Every step below is done with Tab, Shift+Tab, Enter, Space, Escape or the
 * arrow keys only — never a mouse click — and asserts what a keyboard user
 * needs to see:
 *
 * - each control on the path is reachable in Tab order;
 * - every Tab stop on the way is visible: on screen (in the viewport, non-zero
 *   size) and drawn with a focus indicator (an outline, a ring, or an accent
 *   border);
 * - focus moves into a view the user opened and comes back when it closes;
 * - a modal dialog keeps Tab inside it and gives focus back on Escape;
 * - each screen has one h1 and a main landmark.
 *
 * Journeys: first run (connect → sample mode and back → copy the capture command);
 * connect → open a run from the list → open an event in Events →
 * verify the seal in the Trust Center (Integrity) → compare two runs in Diff.
 *
 * No axe in this file: these checks read the browser's own focus state. The
 * gate's axe scans live in `a11y.spec.ts` and `dashboard-a11y.spec.ts`
 * (axe-core is MPL-2.0, allowed as dev-only test tooling by
 * `scripts/check-licenses.mjs`; it never ships in `dist/`).
 */
import { test, expect, type Locator, type Page } from '@playwright/test';
import { RUNS_LIST, STATS, TOKEN, gotoDashboard, mockApi } from './fixtures/dashboard';
import { expectVisibleStop, readFocus, tabTo } from './fixtures/keyboard';

const RUN = 'run-001';
const T = (s: number) => `2026-07-22T10:01:${String(s).padStart(2, '0')}Z`;

/** A capsule with three recorded tool calls, so the Events view lists three rows. */
const capsule = (runId: string) => ({
  run_id: runId,
  capsule_path: `/capsules/${runId}`,
  manifest: { run_id: runId, status: 'completed' },
  trace: [],
  model_calls: [],
  transport_model_calls: [],
  tool_calls: [
    { tool_call_id: 'T1', started_at: T(1), status: 'success', tool_name: 'fetch_page' },
    { tool_call_id: 'T2', started_at: T(2), status: 'success', tool_name: 'parse_table' },
    { tool_call_id: 'T3', started_at: T(3), status: 'success', tool_name: 'write_report' },
  ],
  lineage: [], assets: [], inputs: [], outputs: [],
});

/** `nova verify` on a capsule verified from its own files (self-asserted signer). */
const VERIFY = {
  sealed: true, configured: false, capsule_id: 'c0ffee', valid: true, errors: [],
  signature_ok: true, pae_encoding: 'dsse-v1', signing_intent: null, signing_intent_status: 'signed',
  timestamp_ok: null, timestamp_present: false, timestamp_strict: false, timestamp_trust: 'absent',
  log_integrity_ok: true, log_inclusion: 'carried-proof', sealer_log: 'no-log', log_notes: [],
  unanchored_claims: ['identity-self-asserted', 'log-head-unanchored'],
  capsule_binding_ok: true, capsule_id_ok: true, manifest_file: 'capsule.yaml',
  manifest_present: true, manifest_ok: true, unsealed_manifests: [], unsealed_refs: [],
  evidence_digests_present: true, evidence_digests_ok: true, binding_errors: [],
  identity_trust: 'self-asserted', signer_subject: 'CN=sealer', local_seal_identity: true,
  ca_chain_checked: false, ca_chain_ok: null, ca_chain_reason: null,
  tsa_chain_checked: false, tsa_chain_ok: null, tsa_chain_reason: null,
  capture_tampered: null, special_entries: [],
};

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
    ],
    tool_call_pairs: [],
    output_changes: [],
    skipped_malformed_lines: ZERO,
    first_divergence: {
      index: 1, index_a: 1, index_b: 1, stream: 'model_calls', event_type: 'model_call',
      reason: 'changed', aspects: ['response'], record_id_a: 'MC-2', record_id_b: 'MC-2',
      timeline: 'per_stream',
    },
  },
  summary: { changed: 1, added: 0, removed: 0 },
  sections: { model_calls: { aligned: 2, changed: 1, added: 0, removed: 0 } },
  has_changes: true,
  skipped_malformed_lines: ZERO,
};

function routes() {
  return {
    '/api/runs/run-001': { body: capsule('run-001') },
    '/api/runs/run-002': { body: capsule('run-002') },
    '/api/runs/run-001/verify': { body: VERIFY },
    '/api/diff': { body: DIFF },
  };
}

/** One h1, one main landmark (and the navigation landmark once connected). */
async function expectPageStructure(page: Page, h1: string | RegExp, { shell = true } = {}) {
  await expect(page.getByRole('heading', { level: 1 })).toHaveCount(1);
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(h1);
  await expect(page.getByRole('main')).toHaveCount(1);
  if (shell) await expect(page.getByRole('navigation')).toHaveCount(1);
}

/** Focus is (or, after an effect moves it, becomes) an element inside `container`. */
async function expectFocusInside(container: Locator, step: string) {
  await expect.poll(
    () => container.evaluate((el) => el.contains(document.activeElement) && document.activeElement !== document.body),
    { message: `${step}: focus is not inside the expected view` },
  ).toBe(true);
}

test('connect to the server with the keyboard only', async ({ page }) => {
  await mockApi(page, routes());
  await page.goto('/dashboard');
  await expect(page.getByRole('heading', { name: /Connect to/ })).toBeVisible();
  await expectPageStructure(page, /Connect to/, { shell: false });

  const url = page.getByRole('textbox', { name: 'Server URL' });
  const token = page.getByLabel('Session token');
  const connect = page.getByRole('button', { name: /Connect/ });

  await tabTo(page, url, 'connect: Server URL');
  await page.keyboard.press('ControlOrMeta+a');
  await page.keyboard.type(new URL(page.url()).origin);
  await tabTo(page, token, 'connect: Session token');
  await page.keyboard.type(TOKEN);
  await tabTo(page, connect, 'connect: Connect button');
  await page.keyboard.press('Enter');

  await expect(page.getByRole('navigation')).toBeVisible();
  await expectPageStructure(page, 'Home');
  // The connect form is gone: the next Tab starts at the top of the shell.
  await page.keyboard.press('Tab');
  await expect(page.getByRole('link', { name: 'Skip to main content' })).toBeFocused();
  expectVisibleStop(await readFocus(page), 'shell: skip link');
});

test('finish onboarding with the keyboard only: connect, sample mode, copy the capture command', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await mockApi(page, {
    '/api/stats': { body: { ...STATS, run_count: 0, failed_run_count: 0, passed_run_count: 0 } },
    '/api/runs': { body: { ...RUNS_LIST, runs: [], count: 0, total: 0 } },
  });
  await page.goto('/dashboard');
  await expectPageStructure(page, /Connect to/, { shell: false });

  // Connect.
  await tabTo(page, page.getByRole('textbox', { name: 'Server URL' }), 'connect: Server URL');
  await page.keyboard.press('ControlOrMeta+a');
  await page.keyboard.type(new URL(page.url()).origin);
  await tabTo(page, page.getByLabel('Session token'), 'connect: Session token');
  await page.keyboard.type(TOKEN);
  await page.keyboard.press('Enter');
  const guide = page.getByTestId('onboarding-panel');
  await expect(guide).toBeVisible();
  await expectPageStructure(page, 'Home');

  // Sample mode takes focus when it opens and gives it back when it closes.
  const explore = guide.getByRole('button', { name: 'Explore sample data', exact: true });
  await tabTo(page, explore, 'guide: Explore sample data');
  await page.keyboard.press('Enter');
  const sample = page.getByTestId('sample-mode');
  await expectFocusInside(sample, 'sample mode');
  const secondRun = sample.getByRole('button', { name: /sample-run-2/ });
  await tabTo(page, secondRun, 'sample mode: second run');
  await page.keyboard.press('Space');
  await expect(secondRun).toHaveAttribute('aria-pressed', 'true');
  await tabTo(page, sample.getByRole('button', { name: 'Leave sample mode', exact: true }), 'sample mode: leave', { back: true });
  await page.keyboard.press('Enter');
  await expect(explore).toBeFocused();
  expectVisibleStop(await readFocus(page), 'guide: back on Explore sample data');

  // Describe the workload, pick a level with the arrow keys, copy the command.
  await tabTo(page, guide.getByLabel('Command to capture'), 'guide: Command to capture');
  await page.keyboard.press('ControlOrMeta+a');
  await page.keyboard.type('python -m my_agent');
  await tabTo(page, guide.getByRole('radio', { name: 'standard (default)' }), 'guide: capture level');
  await page.keyboard.press('ArrowRight');
  await expect(guide.getByRole('radio', { name: 'forensic' })).toBeChecked();
  await tabTo(page, guide.getByRole('button', { name: 'Copy capture command' }), 'guide: Copy capture command');
  await page.keyboard.press('Enter');
  await expect(guide.getByRole('status').first()).toHaveText(/^Command copied/);
  expect(await page.evaluate(() => navigator.clipboard.readText()))
    .toBe(`NOVA_CAPTURE_LEVEL=forensic nova capture --output-dir ${RUNS_LIST.capsule_dir} -- python -m my_agent`);
});

test('open a run from the list, then an event in Events, with the keyboard only', async ({ page }) => {
  await mockApi(page, routes());
  await gotoDashboard(page);
  await expectPageStructure(page, 'Home');

  // Sidebar: open the "Runs & Debug" group if it is closed, then the Runs view.
  const group = page.getByRole('navigation').getByRole('button', { name: 'Runs & Debug', exact: true });
  await tabTo(page, group, 'sidebar: Runs & Debug group');
  if ((await group.getAttribute('aria-expanded')) === 'false') {
    await page.keyboard.press('Enter');
    await expect(group).toHaveAttribute('aria-expanded', 'true');
  }
  const runsTab = page.getByRole('navigation').getByTitle(/^Runs\b/);
  await tabTo(page, runsTab, 'sidebar: Runs');
  await page.keyboard.press('Enter');
  await expect(runsTab).toHaveAttribute('aria-current', 'page');
  await expectPageStructure(page, 'Runs');

  // The run list: open run-001. Wait until the view has loaded first: the h1
  // above lives in the shell and is there at once, while the Runs view is a
  // lazy chunk that fills `main` a moment later. Tabbing before that walks off
  // the end of the page (the browser's own "focus leaves the document" stop),
  // which is the test racing the load, not a Tab stop a user could get stuck on.
  const row = page.getByRole('button', { name: /python job_1\.py/ });
  await expect(row).toBeVisible();
  await tabTo(page, row, 'runs: run-001 in the list');
  await page.keyboard.press('Enter');
  const views = page.getByRole('tablist', { name: 'Run detail view' });
  await expect(views).toBeVisible();
  await expect(page.getByRole('main').locator('header h2').filter({ hasText: RUN })).toBeVisible();

  // Into the opened run: the view switcher is the next stop group; arrows pick Events.
  await tabTo(page, views.getByRole('tab', { selected: true }), 'run: view switcher');
  await expect(views.getByRole('tab', { selected: true })).toHaveText('Inspect');
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  const eventsTab = views.getByRole('tab', { name: 'Events' });
  await expect(eventsTab).toBeFocused();
  await expect(eventsTab).toHaveAttribute('aria-selected', 'true');
  expectVisibleStop(await readFocus(page), 'run: Events tab');

  // Tab moves into the Events view; the list is one stop, arrows move the selection.
  const list = page.getByRole('listbox', { name: 'Run events in recorded order' });
  await tabTo(page, list, 'events: event list');
  await expect(list.getByRole('option').nth(0)).toHaveAttribute('aria-selected', 'true');
  await page.keyboard.press('ArrowDown');
  const second = list.getByRole('option').nth(1);
  await expect(second).toHaveAttribute('aria-selected', 'true');
  await expect(list).toBeFocused();
  await expect(list).toHaveAttribute('aria-activedescendant', (await second.getAttribute('id')) ?? '');
  await expect(page.getByRole('region', { name: 'Event detail' })).toContainText('parse_table');
  await expect.poll(() => new URL(page.url()).searchParams.get('event')).toBeTruthy();

  // Escape closes the run; focus goes back to its row in the list, not to the page.
  await page.keyboard.press('Escape');
  await expect(views).toHaveCount(0);
  await expect(row).toBeFocused();
  expectVisibleStop(await readFocus(page), 'runs: back on the run row after Escape');
});

test('a dialog opened from a run keeps focus inside and gives it back on Escape', async ({ page }) => {
  await mockApi(page, routes());
  await gotoDashboard(page, `tab=runs&run=${RUN}`);
  await expect(page.getByRole('tablist', { name: 'Run detail view' })).toBeVisible();

  const trigger = page.getByRole('button', { name: 'Export evidence', exact: true });
  await tabTo(page, trigger, 'run: Export evidence');
  await page.keyboard.press('Enter');

  const dialog = page.getByRole('dialog', { name: 'Export signed evidence bundle' });
  await expect(dialog).toBeVisible();
  await expectFocusInside(dialog, 'dialog: on open');
  // Tab and Shift+Tab wrap inside the dialog; they never reach the page behind it.
  for (let i = 0; i < 4; i += 1) {
    await page.keyboard.press('Tab');
    await expectFocusInside(dialog, `dialog: Tab ${i + 1}`);
    expectVisibleStop(await readFocus(page), `dialog: Tab ${i + 1}`);
  }
  for (let i = 0; i < 4; i += 1) {
    await page.keyboard.press('Shift+Tab');
    await expectFocusInside(dialog, `dialog: Shift+Tab ${i + 1}`);
  }

  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  // Escape closed the dialog only: the run stays open and focus is back on the trigger.
  await expect(page.getByRole('tablist', { name: 'Run detail view' })).toBeVisible();
  await expect(trigger).toBeFocused();
});

test('verify a run in the Trust Center with the keyboard only', async ({ page }) => {
  await mockApi(page, routes());
  await gotoDashboard(page, `tab=runs&run=${RUN}`);
  const views = page.getByRole('tablist', { name: 'Run detail view' });
  await expect(views).toBeVisible();

  await tabTo(page, views.getByRole('tab', { selected: true }), 'run: view switcher');
  // Home and the arrow keys: the tablist is a roving-tabindex widget.
  await page.keyboard.press('Home');
  for (let i = 0; i < 3; i += 1) await page.keyboard.press('ArrowRight');
  const integrity = views.getByRole('tab', { name: 'Integrity' });
  await expect(integrity).toBeFocused();
  await expect(integrity).toHaveAttribute('aria-selected', 'true');

  const panel = page.getByRole('region', { name: 'Seal verification' });
  const verify = panel.getByRole('button', { name: 'Verify seal' });
  await tabTo(page, verify, 'integrity: Verify seal');
  await page.keyboard.press('Enter');

  await expect(page.getByTestId('trust-verdict')).toBeVisible();
  await expect(page.getByRole('list', { name: 'Verification checks' })).toBeVisible();
  // The button stays where it was (now "Verify again") and keeps focus while it ran.
  await expectFocusInside(panel, 'integrity: after Verify seal');
  expectVisibleStop(await readFocus(page), 'integrity: after Verify seal');

  // The per-check list and its actions are reachable onward from the button.
  const copy = panel.getByRole('button', { name: /Copy summary/ });
  await tabTo(page, copy, 'trust center: Copy summary');
});

test('start a diff of two runs with the keyboard only', async ({ page }) => {
  await mockApi(page, routes());
  await gotoDashboard(page, 'tab=runs');
  await expectPageStructure(page, 'Runs');

  // Space ticks a run's comparison checkbox. The list is newest first (run-003,
  // run-002, run-001), so run-002 comes before run-001 in Tab order.
  const pickA = page.getByRole('checkbox', { name: 'Select run run-001 for comparison' });
  const pickB = page.getByRole('checkbox', { name: 'Select run run-002 for comparison' });
  // The list loads after the shell (see the run-list journey above): wait for it.
  await expect(pickA).toBeVisible();
  await tabTo(page, pickB, 'runs: select run-002');
  await page.keyboard.press('Space');
  await expect(pickB).toBeChecked();
  await tabTo(page, pickA, 'runs: select run-001');
  await page.keyboard.press('Space');
  await expect(pickA).toBeChecked();

  // The compare bar appears above the list: Shift+Tab back to it.
  const compare = page.getByRole('button', { name: /Compare selected/ });
  await tabTo(page, compare, 'runs: Compare selected', { back: true });
  await page.keyboard.press('Enter');

  await expectPageStructure(page, 'Diff');
  const view = page.getByTestId('aligned-diff');
  await expect(view.getByRole('heading', { name: 'Aligned comparison' })).toBeVisible();
  // The button that opened Diff is gone with the Runs view: focus moved into the new view.
  await expectFocusInside(page.getByRole('main'), 'diff: after Compare selected');

  const jump = view.getByRole('button', { name: 'Go to first divergence' });
  await tabTo(page, jump, 'diff: Go to first divergence');
  await page.keyboard.press('Enter');
  const first = view.getByRole('table', { name: /Model calls/ }).locator('tr[aria-current="step"]');
  await expect(first).toBeFocused();
});
