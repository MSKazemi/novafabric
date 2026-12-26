/**
 * Run on the server, from a command form. A server started with
 * `nova serve --experimental --console-read` lists each read operation it serves; the
 * form of that command then offers Run and shows the result below. Every /api call is
 * answered by the fixture table, so this runs without a server; what the page sends
 * is read from the request itself.
 */
import { test, expect, type Locator, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, mockApi, VERSION } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';

/** `GET /api/version` of a server that mounts the read operations. */
const WITH_READS = {
  ...VERSION,
  capabilities: [...VERSION.capabilities, ...VERSION.flag_dependent.filter((name) => name.startsWith('console_read_'))],
};

const LABELS = {
  operation: 'label.list',
  result: [
    { label: 'production', version: '1.4.0', moved_at: '2026-12-20T09:00:00Z', moved_by: 'release-bot' },
    { label: 'staging', version: '1.5.0-rc1', moved_at: '2026-12-24T16:30:00Z', moved_by: 'dana' },
  ],
  truncated: false,
  warnings: [],
};

const ONE_LABEL = {
  operation: 'label.get',
  result: { asset: 'model:demo-model', label: 'production', version: '1.4.0' },
  truncated: false,
  warnings: [],
};

const CONSENT = {
  operation: 'consent.verify',
  result: {
    status: 'defective',
    verdicts: [
      { index: 0, consent_id: 'c-1', digest_matches: false, turn_resolves: null, duplicate_id: false, withdrawn: false, ok: false },
    ],
    defects: [],
    manifest_digest: 'sha256:abc',
    notice: 'Record-only.',
  },
  truncated: false,
  warnings: [],
};

async function openForm(page: Page, command: string) {
  await gotoDashboard(page, `tab=commands&cmdview=coverage&covq=${encodeURIComponent(command)}`);
  await page.getByRole('button', { name: `Open form for ${command}`, exact: true }).click();
  await expect(page.getByRole('heading', { name: command, exact: true })).toBeVisible();
}

const run = (page: Page) => page.getByRole('button', { name: 'Run on the server' });

/** The JSON body of the next POST to `path`. */
function nextBody(page: Page, path: string) {
  return page
    .waitForRequest((r) => r.method() === 'POST' && new URL(r.url()).pathname === path)
    .then((r) => r.postDataJSON() as Record<string, unknown>);
}

test('a server without the read operations offers no Run, and the form says how to get it', async ({ page }) => {
  await mockApi(page);
  await openForm(page, 'nova label get');
  await expect(run(page)).toHaveCount(0);
  await expect(page.getByTestId('run-unavailable')).toContainText(
    'This server cannot run this command. Copy it and run it in a terminal.',
  );
  await expect(page.getByTestId('run-unavailable')).toContainText('nova serve --experimental --console-read');
  await expect(page.getByText('Copy only')).toBeVisible();
});

test('a command no server can run stays copy only on a server with the read operations', async ({ page }) => {
  await mockApi(page, { '/api/version': { body: WITH_READS } });
  await openForm(page, 'nova label set');
  await expect(run(page)).toHaveCount(0);
  await expect(page.getByTestId('run-unavailable')).toHaveCount(0);
  await expect(page.getByText('Copy only')).toBeVisible();
});

/** Press Tab (or Shift+Tab) until `target` has the focus, as a keyboard user does. */
async function tabTo(page: Page, target: Locator, key: 'Tab' | 'Shift+Tab' = 'Tab') {
  for (let presses = 0; presses < 40; presses++) {
    if (await target.evaluate((el) => el === document.activeElement)) return;
    await page.keyboard.press(key);
  }
  await expect(target).toBeFocused();
}

test('with the keyboard only: fill, run, read the result, copy the command', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await mockApi(page, { '/api/version': { body: WITH_READS }, '/api/console/read/label-list': { body: LABELS } });
  await openForm(page, 'nova label list');
  const copy = page.getByRole('button', { name: 'Copy command to clipboard' });
  await expect(run(page)).toBeDisabled();
  // Copy is off until the value is there, so the walk starts at the field.
  await page.locator('#cmd-field-asset').focus();
  await page.keyboard.type('model:demo-model');
  const same = 'nova label list model:demo-model --json';
  await expect(page.getByTestId('command-preview')).toHaveText(same);

  const body = nextBody(page, '/api/console/read/label-list');
  await tabTo(page, run(page));
  await page.keyboard.press('Enter');
  expect(await body).toEqual({ asset: 'model:demo-model' });
  await expect(page.getByRole('heading', { name: 'Result' })).toBeFocused();

  // The result is next in the tab order: its views, then the table.
  await page.keyboard.press('Tab');
  await expect(page.getByRole('radio', { name: 'Table' })).toBeFocused();
  await page.keyboard.press('ArrowRight');
  await expect(page.getByTestId('result-json')).toContainText('release-bot');
  await page.keyboard.press('Tab');
  await expect(page.getByTestId('result-json')).toBeFocused();

  await tabTo(page, copy, 'Shift+Tab');
  await page.keyboard.press('Enter');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(same);
});

test('a verify command takes a run from the server list and shows Failed with its reason', async ({ page }) => {
  await mockApi(page, {
    '/api/version': { body: WITH_READS },
    '/api/console/read/consent-verify': { body: CONSENT },
  });
  // The command is on the Evidence tab, so its Coverage row links there; the form keeps its own address.
  await gotoDashboard(page, `tab=commands&cmd=${encodeURIComponent('nova consent verify')}`);
  await expect(page.getByRole('heading', { name: 'nova consent verify', exact: true })).toBeVisible();
  const capsule = page.locator('#cmd-field-capsule');
  await capsule.focus();
  await page.getByRole('listbox', { name: 'Suggestions' }).getByRole('option').first().click();
  const runId = await capsule.inputValue();
  expect(runId).not.toBe('');
  await expect(page.getByTestId('command-preview')).toHaveText(`nova consent verify --capsule ${runId} --json`);

  const body = nextBody(page, '/api/console/read/consent-verify');
  await run(page).click();
  expect(await body).toEqual({ run_id: runId });
  await expect(page.getByTestId('result-verdict')).toContainText('Failed');
  await expect(page.getByTestId('result-verdict')).toContainText('entry 0: digest_matches is false');
  await expect(page.getByRole('table', { name: 'Checked by nova consent verify' })).toContainText('unchecked');
});

test('a list is shown as a table, and the same result can be read as JSON', async ({ page }) => {
  await mockApi(page, { '/api/version': { body: WITH_READS }, '/api/console/read/label-list': { body: LABELS } });
  await openForm(page, 'nova label list');
  await page.locator('#cmd-field-asset').fill('model:demo-model');
  await run(page).click();
  const table = page.getByRole('table');
  await expect(table.getByRole('row')).toHaveCount(3);
  await expect(table).toContainText('release-bot');
  await expect(page.getByText(/^2 rows/)).toBeVisible();
  await page.getByRole('radio', { name: 'JSON' }).click();
  await expect(page.getByTestId('result-json')).toContainText('"moved_by": "dana"');
});

test('a refusal is shown with the reason of the server, never as an empty result', async ({ page }) => {
  await mockApi(page, {
    '/api/version': { body: WITH_READS },
    '/api/console/read/label-list': { status: 422, body: { detail: 'asset: not a valid asset name' } },
  });
  await openForm(page, 'nova label list');
  await page.locator('#cmd-field-asset').fill('model:demo-model');
  await run(page).click();
  const alert = page.getByRole('alert');
  await expect(alert).toContainText('asset: not a valid asset name');
  await expect(page.getByText(/found nothing/)).toHaveCount(0);
});

test('a value the server would not use turns Run off and names the option', async ({ page }) => {
  await mockApi(page, { '/api/version': { body: WITH_READS } });
  await openForm(page, 'nova pricing show');
  await page.locator('#cmd-field-model-id').fill('gpt-4o');
  await expect(run(page)).toBeEnabled();
  await page.locator('#cmd-field-pricing-catalog').fill('/etc/nova/prices.yaml');
  await expect(run(page)).toBeDisabled();
  await expect(page.getByTestId('run-ignored-options')).toContainText('--pricing-catalog');
});

test('the Coverage view marks the forms that can run', async ({ page }) => {
  await mockApi(page);
  await gotoDashboard(page, 'tab=commands&cmdview=coverage&covq=--console-read');
  // The header row and the forms that can run.
  await expect(page.getByRole('row')).toHaveCount(37);
  await expect(page.getByRole('row', { name: /nova label get\b/ })).toContainText('Runs on a server');
});

for (const { label, width, height } of [
  { label: 'desktop', width: 1440, height: 900 },
  { label: 'phone', width: 390, height: 844 },
]) {
  test(`at ${label} width a result does not scroll the page sideways and axe finds nothing serious`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width, height });
    await mockApi(page, { '/api/version': { body: WITH_READS }, '/api/console/read/label-list': { body: LABELS } });
    await openForm(page, 'nova label list');
    await page.locator('#cmd-field-asset').fill('model:demo-model');
    await run(page).click();
    await expect(page.getByRole('table')).toBeVisible();
    await expect(page.getByRole('table').getByRole('row')).toHaveCount(3);
    expect((await pageLevelOverflow(page)).offenders).toEqual([]);
    const results = await new AxeBuilder({ page }).analyze();
    const serious = results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
    expect(serious, JSON.stringify(serious.map((v) => [v.id, v.nodes.length]))).toEqual([]);
  });
}
