/**
 * The Incidents tab shows the full record of one incident and every reporting deadline,
 * as `nova incident status <id>` prints them: from a row, or by id for an incident the
 * list does not hold. It reads only, and says so when the id is unknown or refused.
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, INCIDENTS, mockApi } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';

const STANDARD = {
  obligation: 'art73_2_standard',
  basis: 'Art. 73(2) — standard serious incident: report no later than 15 days after awareness',
  anchor: '2026-07-28T08:30:00+00:00',
  deadline: '2099-01-01T08:30:00+00:00',
  days_remaining: 26000,
  overdue: false,
};
const WIDESPREAD = {
  obligation: 'art73_3_widespread_or_critical_infra',
  basis:
    'Art. 73(3) — widespread infringement or serious incident affecting critical infrastructure: no later than 2 days after awareness',
  anchor: '2026-07-28T08:30:00+00:00',
  deadline: '2026-07-30T08:30:00+00:00',
  days_remaining: -100,
  overdue: true,
};

const LISTED = { ...INCIDENTS.incidents[0], deadlines: [WIDESPREAD, STANDARD], attestation_ref: null };
const OLDER = {
  id: 'inc-older',
  title: 'Older incident outside the list',
  classification: 'serious_incident',
  severity: 'critical',
  status: 'open',
  occurred_at: '2026-03-01T09:00:00+00:00',
  aware_at: null,
  run_ids: [],
  attestation_ref: null,
  deadlines: [WIDESPREAD, STANDARD],
};

const ROUTES = {
  '/api/incidents': { body: { ...INCIDENTS, incidents: [LISTED] } },
  '/api/incidents/inc-older': { body: { ok: true, incident: OLDER } },
  '/api/incidents/inc-nope': { body: { ok: false, error: 'incident not found: inc-nope' } },
  '/api/incidents/inc-secret': { status: 403, body: { detail: 'the token lacks the read scope' } },
};

/** Every request to the API that is not a read, from now on. */
function writesOf(page: Page): string[] {
  const writes: string[] = [];
  page.on('request', (r) => {
    if (r.method() !== 'GET' && new URL(r.url()).pathname.startsWith('/api/')) writes.push(`${r.method()} ${r.url()}`);
  });
  return writes;
}

const deadlines = (page: Page, id: string) => page.getByRole('table', { name: `Reporting deadlines of ${id}` });

test('a row opens the record and every deadline with its basis, and writes nothing', async ({ page }) => {
  await mockApi(page, ROUTES);
  await gotoDashboard(page, 'tab=incidents');
  const writes = writesOf(page);
  await page.getByRole('button', { name: 'Triage incident Fixture incident' }).click();
  const panel = page.getByRole('dialog', { name: /Triage — Fixture incident/ });
  await expect(panel.getByRole('heading', { name: 'Record and reporting deadlines' })).toBeVisible();

  const table = deadlines(page, 'inc-001');
  await expect(table.getByRole('columnheader')).toHaveText(['Obligation and basis', 'Due', 'State']);
  const overdue = table.getByRole('row', { name: /Art\. 73\(3\) widespread or critical infrastructure/ });
  await expect(overdue).toContainText(/Overdue by \d+d/);
  await expect(overdue).toContainText('no later than 2 days after awareness');
  const due = table.getByRole('row', { name: /Art\. 73\(2\) standard/ });
  await expect(due).toContainText(/Due in \d+d/);
  await expect(due).toContainText('no later than 15 days after awareness');
  await expect(panel.getByText('Note: deadlines are operational aids, not legal advice (ADR-0088).')).toBeVisible();
  expect(writes).toEqual([]);
});

test('keyboard only: an id that is not in the list opens its record, and Esc returns to the field', async ({ page }) => {
  await mockApi(page, ROUTES);
  await gotoDashboard(page, 'tab=incidents');
  const writes = writesOf(page);
  await expect(page.getByRole('button', { name: 'Triage incident Fixture incident' })).toBeVisible();
  await expect(page.getByText('Older incident outside the list')).toHaveCount(0);

  const field = page.getByLabel('Incident id', { exact: true });
  await field.focus();
  await page.keyboard.type('inc-older');
  await page.keyboard.press('Enter');

  const panel = page.getByRole('dialog', { name: /Triage — Older incident outside the list/ });
  await expect(panel).toBeVisible();
  await expect(panel.getByText('Not set')).toBeVisible();
  await expect(panel.getByText('The clock uses the time of occurrence.')).toBeVisible();
  await expect(deadlines(page, 'inc-older').getByRole('row')).toHaveCount(3);
  await expect(panel.getByText('nova incident status inc-older')).toBeVisible();

  await page.keyboard.press('Escape');
  await expect(panel).toHaveCount(0);
  await expect(field).toBeFocused();
  expect(writes).toEqual([]);
});

test('an unknown id and a refused id each say what happened and open nothing', async ({ page }) => {
  await mockApi(page, ROUTES);
  await gotoDashboard(page, 'tab=incidents');
  const field = page.getByLabel('Incident id', { exact: true });
  const failure = page.getByTestId('incident-open-failure');

  await field.fill('inc-nope');
  await page.getByRole('button', { name: 'Open record' }).click();
  await expect(failure).toHaveText('No incident was opened for the id inc-nope: incident not found: inc-nope.');
  await expect(page.getByRole('dialog')).toHaveCount(0);

  await field.fill('inc-secret');
  await page.getByRole('button', { name: 'Open record' }).click();
  await expect(failure).toContainText('This token may not read incident inc-secret');
  await expect(failure).toContainText('the token lacks the read scope');
  await expect(page.getByRole('dialog')).toHaveCount(0);

  // A good id after a failure clears the message.
  await field.fill('inc-older');
  await page.getByRole('button', { name: 'Open record' }).click();
  await expect(page.getByRole('dialog', { name: /Triage — Older incident outside the list/ })).toBeVisible();
  await expect(failure).toHaveCount(0);
});

test('a link with ?incident= opens the record of an incident the list does not hold', async ({ page }) => {
  await mockApi(page, ROUTES);
  await gotoDashboard(page, 'tab=incidents&incident=inc-older');
  await expect(page.getByRole('dialog', { name: /Triage — Older incident outside the list/ })).toBeVisible();
  await expect(deadlines(page, 'inc-older')).toBeVisible();
});

for (const { label, width, height } of [
  { label: 'desktop', width: 1440, height: 900 },
  { label: 'phone', width: 390, height: 844 },
]) {
  test(`at ${label} width the record does not scroll the page sideways and axe finds nothing serious`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width, height });
    await mockApi(page, ROUTES);
    await gotoDashboard(page, 'tab=incidents');
    expect((await pageLevelOverflow(page)).offenders).toEqual([]);
    await page.getByLabel('Incident id', { exact: true }).fill('inc-older');
    await page.getByRole('button', { name: 'Open record' }).click();
    await expect(deadlines(page, 'inc-older')).toBeVisible();
    expect((await pageLevelOverflow(page)).offenders).toEqual([]);
    // The table fits its panel: the state of a deadline is never off screen.
    const region = page.getByRole('region', { name: 'Reporting deadlines of inc-older' });
    expect(await region.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    const results = await new AxeBuilder({ page }).analyze();
    const serious = results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
    expect(serious, JSON.stringify(serious.map((v) => [v.id, v.nodes.length]))).toEqual([]);
  });
}
