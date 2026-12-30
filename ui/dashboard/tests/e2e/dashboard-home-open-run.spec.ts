/**
 * Home → Recent Activity → "Open", through the real run inspector: the second of
 * two identical commands, a run the Runs list has not loaded, and every answer
 * that is not the run. No other run is ever shown in its place.
 */
import { expect, test, type Page } from '@playwright/test';
import { RUNS_LIST, gotoDashboard, makeRun, mockApi, runSearchPage, urlParam } from './fixtures/dashboard';

const COMMAND = ['python', 'agent.py'];
const FIRST = { ...makeRun(1), command: COMMAND, status: 'success' };
const SECOND = { ...makeRun(7), command: COMMAND, status: 'failure' };

const capsule = (id: string, manifest: Record<string, unknown> = {}) => ({
  run_id: id, capsule_path: `/capsules/${id}`, manifest: { run_id: id, ...manifest },
  trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
});

/** The heading of the open run. Absent while nothing, or a refusal, is shown. */
const openedRun = (page: Page) =>
  page.getByRole('main').locator('header h2').filter({ hasText: /^run-\d+$/ });
const openButton = (page: Page, id: string) =>
  page.getByRole('button', { name: new RegExp(`^Open run ${id},`) });

/** Home lists both runs; the Runs view has loaded only the first one. */
async function home(page: Page, detail: Parameters<typeof mockApi>[1] = {}) {
  await mockApi(page, {
    '/api/runs': { body: { ...RUNS_LIST, runs: [FIRST, SECOND], count: 2, total: 2 } },
    '/api/runs/search': { body: runSearchPage({ items: [FIRST] }) },
    '/api/runs/run-001': { body: capsule('run-001') },
    '/api/runs/run-007': { body: capsule('run-007') },
    ...detail,
  });
  await gotoDashboard(page);
  await expect(openButton(page, 'run-007')).toBeVisible();
}

for (const use of ['click', 'Enter', 'Space'] as const) {
  test(`${use} opens the failed run of two identical commands, outside the loaded list`, async ({ page }) => {
    const asked: string[] = [];
    page.on('request', (request) => {
      const { pathname } = new URL(request.url());
      if (/^\/api\/runs\/run-\d+$/.test(pathname)) asked.push(pathname);
    });
    await home(page);
    await expect(openButton(page, 'run-007')).toHaveAccessibleName('Open run run-007, failure');

    if (use === 'click') await openButton(page, 'run-007').click();
    else {
      await openButton(page, 'run-007').focus();
      await page.keyboard.press(use);
    }

    await expect.poll(() => urlParam(page, 'run')).toBe('run-007');
    await expect(openedRun(page)).toHaveText('run-007');
    // The other row has the same command: it was never asked for.
    expect([...new Set(asked)]).toEqual(['/api/runs/run-007']);
    expect(page.url()).not.toContain('agent.py');

    // Back returns to the button that opened the run; View all still opens the whole list.
    await page.goBack();
    await expect(openButton(page, 'run-007')).toBeFocused();
    await page.getByRole('button', { name: /View all/ }).click();
    await expect.poll(() => new URL(page.url()).search).toBe('?tab=runs');
    await expect(page.locator('[data-run-row="run-001"]')).toBeVisible();
    await expect(openedRun(page)).toHaveCount(0);
  });
}

for (const [name, answer, message] of [
  ['missing', { status: 404, body: { detail: 'Run not found' } }, /not found/i],
  ['denied', { status: 403, body: { detail: 'access denied' } }, /Refused: run detail/],
  ['another run', { body: capsule('run-001') }, /does not match the requested run ID/],
  ['malformed', { body: { nonsense: true } }, /does not match the requested run ID/],
] as const) {
  test(`a ${name} answer is reported and no other run is shown`, async ({ page }) => {
    await home(page, { '/api/runs/run-007': answer });
    await openButton(page, 'run-007').click();

    await expect(page.getByRole('main').getByRole('alert')).toContainText(message);
    await expect(openedRun(page)).toHaveCount(0);
    expect(urlParam(page, 'run')).toBe('run-007');

    await page.goBack();
    await expect(openButton(page, 'run-007')).toBeFocused();
  });
}

test('a late answer shows no other run while it is waited for', async ({ page }) => {
  await home(page);
  let release: (() => void) | undefined;
  await page.route((url) => url.pathname === '/api/runs/run-007', async (route) => {
    await new Promise<void>((resolve) => { release = resolve; });
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(capsule('run-007')) });
  });
  await openButton(page, 'run-007').click();

  await expect.poll(() => release !== undefined).toBe(true);
  await expect(openedRun(page)).toHaveCount(0);
  release!();
  await expect(openedRun(page)).toHaveText('run-007');
});

test('an incomplete capture is named on the row and in the opened run', async ({ page }) => {
  await home(page, {
    '/api/runs': { body: { ...RUNS_LIST, runs: [FIRST, { ...SECOND, capture_incomplete: true }], count: 2, total: 2 } },
    '/api/runs/run-007': { body: capsule('run-007', { metadata: { capture_incomplete: 'killed' } }) },
  });
  await expect(openButton(page, 'run-007')).toHaveAccessibleName('Open run run-007, capture incomplete');
  await openButton(page, 'run-007').click();

  await expect(openedRun(page)).toHaveText('run-007');
  await expect(page.getByRole('main')).toContainText(/capture incomplete/i);
});
