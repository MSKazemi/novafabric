/**
 * Runs → Sessions: from the command palette to the run of the first failure and back to the same
 * turn, with the keyboard only; the actions and time of that task; one read per step and no write;
 * no sideways scroll and no serious axe finding at 1440 and 390 px in both themes.
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, mockApi, revealTab, tabButton, urlParam, VERSION } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';

const SID = '01JSESSIONAAAAAAAAAAAAAAAA';
const OTHER = '01JSESSIONBBBBBBBBBBBBBBBB';
const digest = `sha256:${'a'.repeat(64)}`;

const turn = (sequence: number, runId: string, over: Record<string, unknown> = {}) => ({
  member: { run_id: runId, capsule_ref: digest, sequence, started_at: '2026-12-25T10:00:00Z', role: 'user-turn' },
  status: 'ok', run_status: 'success', duration_ms: 2100, ...over,
});

const MEMBERS = [
  turn(0, 'run-001'),
  turn(1, 'run-002'),
  turn(2, 'run-003', { run_status: 'failure', duration_ms: 400 }),
  turn(3, '01JRUNTHATISNOTHEREANYMORE00', { status: 'missing', run_status: undefined, duration_ms: undefined }),
];

const SHOW = {
  session: {
    schema_version: '0.1.0', session_id: SID, session_kind: 'conversation',
    created_at: '2026-12-25T09:00:00Z', member_runs: MEMBERS.map((m) => m.member),
  },
  members: MEMBERS,
  stats: {
    turns: 4, resolved: 3, missing: 1, tampered: 0, total_duration_ms: 4600, duration_reported_members: 3,
    total_tokens: 1234, tokens_reported_members: 3, cost_reported_members: 0,
  },
};

const LIST = [
  { session_id: SID, session_kind: 'conversation', created_at: '2026-12-25T09:00:00Z', member_runs: SHOW.session.member_runs },
  { session_id: OTHER, session_kind: 'workflow', created_at: '2026-12-24T09:00:00Z', member_runs: [] },
];

/** A server started with `--console-read`: it lists the read operations it serves. */
const WITH_READS = {
  ...VERSION,
  capabilities: [...VERSION.capabilities, ...VERSION.flag_dependent.filter((name) => name.startsWith('console_read_'))],
};

const read = (operation: string, result: unknown) => ({ body: { operation, result, truncated: false, warnings: [] } });

async function open(page: Page, query: string) {
  await mockApi(page, {
    '/api/version': { body: WITH_READS },
    '/api/console/read/session-list': read('session-list', LIST),
    '/api/console/read/session-show': read('session-show', SHOW),
    '/api/runs/run-003': {
      body: {
        run_id: 'run-003', capsule_path: '/capsules/run-003', manifest: { run_id: 'run-003' },
        trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
      },
    },
  });
  await gotoDashboard(page, query);
}

const turns = (page: Page) => page.getByRole('list', { name: 'Turns, in order' }).getByRole('listitem');

async function seriousViolations(page: Page) {
  const results = await new AxeBuilder({ page }).analyze();
  return results.violations
    .filter((v) => v.impact === 'serious' || v.impact === 'critical')
    .map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`);
}

/** Press `key` until `name` has the focus; every press is one action of the task. */
async function reach(page: Page, name: RegExp | string, max = 80): Promise<number> {
  const target = page.getByRole('button', { name }).first();
  for (let presses = 1; presses <= max; presses += 1) {
    await page.keyboard.press('Tab');
    if (await target.evaluate((el) => el === document.activeElement).catch(() => false)) return presses;
  }
  throw new Error(`${String(name)} not reached with Tab in ${max} stops`);
}

test('keyboard only: palette, session, first failure, and Back to the same turn', async ({ page }) => {
  const reads: string[] = [];
  const writes: string[] = [];
  page.on('request', (r) => {
    const { pathname } = new URL(r.url());
    if (pathname.startsWith('/api/console/read/')) reads.push(pathname.split('/').pop()!);
    else if (pathname.startsWith('/api/') && r.method() !== 'GET' && pathname !== '/api/stream-ticket') writes.push(pathname);
  });
  await open(page, 'tab=home');
  const started = Date.now();
  let actions = 0;
  const press = async (key: string) => { await page.keyboard.press(key); actions += 1; };

  await press('Control+k');
  await page.keyboard.type('sessions');
  actions += 1;
  await press('Enter');
  await expect(page.locator('#main-content')).toBeFocused();
  await expect(page.getByRole('button', { name: new RegExp(SID) })).toBeVisible();
  actions += await reach(page, new RegExp(SID));
  await press('Enter');
  await expect(turns(page)).toHaveCount(4);
  await expect(turns(page).nth(2)).toContainText('First failure');
  actions += await reach(page, 'Open first failure');
  await press('Enter');
  await expect.poll(() => urlParam(page, 'run')).toBe('run-003');
  expect(urlParam(page, 'sub')).toBeNull();
  // The address alone proves nothing: the run itself is on the screen, not a load error.
  const run = page.getByRole('region', { name: 'Run detail' });
  await expect(run.getByRole('heading', { name: 'run-003' })).toBeVisible();
  await expect(run.getByRole('alert')).toHaveCount(0);
  const seconds = (Date.now() - started) / 1000;
  console.log(`first failure of a session, after: ${actions} actions, ${seconds.toFixed(1)}s`);

  await page.goBack();
  await expect(page.getByRole('button', { name: 'Open run, turn 2' })).toBeFocused();
  expect(urlParam(page, 'session')).toBe(SID);
  // Once for the list and once per opening of the session: no write at any step.
  expect(reads.filter((r) => r === 'session-show').length).toBe(2);
  expect(writes).toEqual([]);
});

/**
 * The same task with a pointer, from the Runs view to the run where the session first failed. It
 * also runs on a build without the screen, where the way is through the two session command forms,
 * so the numbers before and after come from one script. One action is one click, one typed value
 * or one key.
 */
test('main task: the actions and time to the run of the first failure', async ({ page }, testInfo) => {
  await open(page, 'tab=runs');
  const sessions = page.getByRole('button', { name: 'Sessions', exact: true });
  await expect(page.getByRole('button', { name: /python job_3\.py/ })).toBeVisible();
  const journey = (await sessions.count()) ? 'one screen' : 'before the screen';
  let actions = 0;
  const act = async (step: () => Promise<unknown>) => { actions += 1; await step(); };
  const run = page.getByRole('region', { name: 'Run detail' });
  const started = Date.now();

  if (journey === 'one screen') {
    await act(() => sessions.click());
    await act(() => page.getByRole('button', { name: new RegExp(SID) }).click());
    await expect(turns(page).nth(2)).toContainText('First failure');
    await act(() => page.getByRole('button', { name: 'Open first failure' }).click());
  } else {
    // The palette opens the form of a command that has no screen.
    const openForm = async (command: string) => {
      await act(() => page.keyboard.press('Control+k'));
      const palette = page.getByRole('dialog', { name: 'Command palette' });
      await act(() => palette.getByRole('combobox', { name: 'Search commands' }).fill(command));
      await expect(palette.getByRole('option', { selected: true })).toContainText(command);
      await act(() => page.keyboard.press('Enter'));
      await expect(page.getByRole('heading', { name: command, exact: true })).toBeVisible();
    };
    const runIt = () => act(() => page.getByRole('button', { name: 'Run on the server' }).click());
    await openForm('nova session list');
    await runIt();
    await expect(page.getByRole('table')).toContainText(SID);
    await openForm('nova session show');
    await act(() => page.locator('#cmd-field-session-id').fill(SID));
    await runIt();
    await expect(page.getByText('run-003', { exact: false }).first()).toBeVisible();
    await revealTab(page, 'Runs');
    await act(() => tabButton(page, 'Runs').click());
    await act(() => page.getByRole('button', { name: /python job_3\.py/ }).click());
  }
  await expect(run.getByRole('heading', { name: 'run-003' })).toBeVisible();

  const measured = { journey, actions, scriptedMs: Date.now() - started };
  console.log(`[sessions] ${JSON.stringify(measured)}`);
  await testInfo.attach('measure', { body: JSON.stringify(measured), contentType: 'application/json' });
});

test('the Runs list leads to the sessions and back', async ({ page }) => {
  await open(page, 'tab=runs');
  const sessions = page.getByRole('button', { name: 'Sessions', exact: true });
  await sessions.focus();
  await page.keyboard.press('Enter');
  await expect.poll(() => urlParam(page, 'sub')).toBe('sessions');
  const runs = page.getByRole('button', { name: 'Runs', exact: true }).last();
  await runs.focus();
  await page.keyboard.press('Enter');
  await expect.poll(() => urlParam(page, 'sub')).toBeNull();
  await expect(page.locator('[data-run-row]').first()).toBeAttached();
});

for (const scheme of ['light', 'dark'] as const) {
  for (const [width, height] of [[1440, 900], [390, 844]] as const) {
    test(`at ${width}px, ${scheme}: no sideways scroll and no serious axe finding`, async ({ page }) => {
      test.setTimeout(120_000);
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width, height });
      await open(page, 'tab=runs&sub=sessions');
      const check = async (state: string) => {
        expect((await pageLevelOverflow(page)).offenders, state).toEqual([]);
        expect(await seriousViolations(page), state).toEqual([]);
      };
      await expect(page.getByRole('button', { name: new RegExp(SID) })).toBeVisible();
      await check('list');
      await page.screenshot({ path: test.info().outputPath(`sessions-list-${width}-${scheme}.png`), fullPage: true });
      await page.getByRole('button', { name: new RegExp(SID) }).click();
      await expect(turns(page)).toHaveCount(4);
      await check('session');
      await page.screenshot({ path: test.info().outputPath(`sessions-${width}-${scheme}.png`), fullPage: true });
      await page.getByText('Copy only commands (7)').click();
      await check('commands open');
    });
  }
}
