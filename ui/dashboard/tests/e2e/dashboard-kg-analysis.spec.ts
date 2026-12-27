/**
 * KG tab → "Analyse a run's lineage": the anomaly scan, the attack path and the blast
 * radius of one run, each on its own server route. Every /api call is answered by the
 * fixture table, so this runs without a server; what the page sends is read from the
 * request itself.
 */
import { test, expect, type Locator, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, mockApi } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';

const DETECT = {
  ok: true,
  count: 2,
  capsule_path: '/var/lib/nova/capsules/run-1',
  findings: [
    {
      finding_id: 'f-1',
      subject_ref: 'spkg:edge:run:agent-7->dataset:payroll',
      score: 0.91234,
      method: 'isolation-forest',
      detector_id: 'spkg-edge',
      explanation: { attack_technique_id: 'T1530', rationale: 'This agent never read this dataset before.' },
    },
    {
      finding_id: 'f-2',
      subject_ref: 'spkg:edge:model:gpt-4o->run:agent-7',
      score: 0.4,
      method: 'isolation-forest',
      detector_id: 'spkg-edge',
      explanation: { attack_technique_id: '', rationale: 'A new model for this agent.' },
    },
  ],
};

const PATH_FOUND = {
  ok: true,
  from_entity: 'run:agent-7',
  to_entity: 'dataset:payroll',
  max_depth: 6,
  path_found: true,
  hops: 2,
  unknown_entities: [],
};

const RADIUS = {
  ok: true,
  entity: 'model:gpt-4o',
  direction: 'upstream',
  max_depth: 3,
  entity_known: true,
  truncated: true,
  count: 2,
  entities: [
    { kind: 'dataset', ref: 'dataset:training-set' },
    { kind: 'run', ref: 'run:fine-tune-3' },
  ],
};

function panel(page: Page) {
  return page.getByRole('region', { name: "Analyse a run's lineage" });
}

/** A form field by its exact label: "Run" and "To" are also part of the copy button's name. */
function field(scope: Locator, label: string) {
  return scope.getByLabel(label, { exact: true });
}

/** The JSON body of the next POST to `path`. */
function nextBody(page: Page, path: string) {
  return page
    .waitForRequest((r) => r.method() === 'POST' && new URL(r.url()).pathname === path)
    .then((r) => r.postDataJSON() as Record<string, unknown>);
}

test('the anomaly scan sends the run and the count, and lists the unusual edges', async ({ page }) => {
  await mockApi(page, { '/api/kg/detect': { body: DETECT } });
  await gotoDashboard(page, 'tab=kg');
  const p = panel(page);
  await expect(p).toBeVisible();
  // Nothing can be run before a run is named.
  await expect(p.getByRole('button', { name: 'Scan' })).toBeDisabled();

  await field(p, 'Run').fill('run-1');
  await field(p, 'Findings to show').fill('2');
  await expect(p.getByTestId('analysis-command')).toHaveText('nova kg detect run-1 --top 2');

  const body = nextBody(page, '/api/kg/detect');
  await p.getByRole('button', { name: 'Scan' }).click();
  expect(await body).toEqual({ capsule_path: 'run-1', top: 2 });

  await expect(p.getByText('2 unusual edges, the most unusual first.')).toBeVisible();
  const table = p.getByRole('table', { name: 'Unusual edges of run-1' });
  await expect(table.getByRole('row')).toHaveCount(3);
  const first = table.getByRole('row').nth(1);
  await expect(first).toContainText('run:agent-7->dataset:payroll');
  await expect(first).toContainText('0.912');
  await expect(first).toContainText('T1530');
  await expect(first).toContainText('This agent never read this dataset before.');
});

test('the attack path is chosen and run with the keyboard only', async ({ page }) => {
  await mockApi(page, { '/api/kg/attack-path': { body: PATH_FOUND } });
  await gotoDashboard(page, 'tab=kg');
  const p = panel(page);
  await p.getByRole('radio', { name: 'Anomaly scan' }).focus();
  await page.keyboard.press('ArrowRight');
  await expect(p.getByRole('radio', { name: 'Attack path' })).toHaveAttribute('aria-checked', 'true');

  await field(p, 'Run').fill('run-1');
  await field(p, 'From').fill('run:agent-7');
  await field(p, 'To').fill('dataset:payroll');
  await field(p, 'Greatest depth').fill('6');

  const body = nextBody(page, '/api/kg/attack-path');
  await p.getByRole('button', { name: 'Find path' }).focus();
  await page.keyboard.press('Enter');
  expect(await body).toEqual({
    capsule_path: 'run-1',
    from_entity: 'run:agent-7',
    to_entity: 'dataset:payroll',
    max_depth: 6,
  });
  await expect(p.getByText('A path exists: 2 hops from run:agent-7 to dataset:payroll.')).toBeVisible();
});

test('a server without the lineage extra says so, with the way to install it', async ({ page }) => {
  await mockApi(page, {
    '/api/kg/attack-path': {
      body: { ok: false, error: 'spkg extra is not installed', note: 'Install novafabric[spkg].' },
    },
  });
  await gotoDashboard(page, 'tab=kg');
  const p = panel(page);
  await p.getByRole('radio', { name: 'Attack path' }).click();
  await field(p, 'Run').fill('run-1');
  await field(p, 'From').fill('run:a');
  await field(p, 'To').fill('run:b');
  await p.getByRole('button', { name: 'Find path' }).click();
  const alert = p.getByRole('alert');
  await expect(alert).toContainText('The server could not run this analysis.');
  await expect(alert).toContainText('spkg extra is not installed');
  await expect(alert).toContainText('Install novafabric[spkg].');
  // A failure is never shown as "no path".
  await expect(p.getByText(/No path from/)).toHaveCount(0);
});

test('the blast radius asks for the chosen direction and says where the search stopped', async ({ page }) => {
  await mockApi(page, { '/api/kg/blast-radius': { body: RADIUS } });
  await gotoDashboard(page, 'tab=kg');
  const p = panel(page);
  await p.getByRole('radio', { name: 'Blast radius' }).click();
  await field(p, 'Run').fill('run-1');
  await field(p, 'Entity').fill('model:gpt-4o');
  await p.getByRole('radio', { name: 'Where it comes from' }).click();
  await field(p, 'Greatest depth').fill('3');
  await expect(p.getByTestId('analysis-command')).toHaveText(
    'nova kg blast-radius run-1 --entity model:gpt-4o --upstream --max-depth 3',
  );

  const body = nextBody(page, '/api/kg/blast-radius');
  await p.getByRole('button', { name: 'Trace' }).click();
  expect(await body).toEqual({ capsule_path: 'run-1', entity: 'model:gpt-4o', upstream: true, max_depth: 3 });

  await expect(p.getByText('model:gpt-4o comes from 2 entities.')).toBeVisible();
  await expect(p.getByTestId('lineage-analysis-part')).toHaveText('The search stopped at depth 3. There may be more beyond it.');
  const table = p.getByRole('table', { name: 'Entities that model:gpt-4o comes from' });
  await expect(table.getByRole('row')).toHaveCount(3);
});

test('a refused token is named as refused, not as an empty result', async ({ page }) => {
  await mockApi(page, { '/api/kg/detect': { status: 403, body: { detail: 'scope read is required' } } });
  await gotoDashboard(page, 'tab=kg');
  const p = panel(page);
  await field(p, 'Run').fill('run-1');
  await p.getByRole('button', { name: 'Scan' }).click();
  await expect(p.getByRole('alert')).toContainText('This token may not run this analysis.');
  await expect(p.getByText(/no lineage edges/)).toHaveCount(0);
});

test('the panel is there when the server has no knowledge graph store', async ({ page }) => {
  // /api/kg/status is not mocked: the fixture answers 404, as a server without the store does.
  await mockApi(page);
  await gotoDashboard(page, 'tab=kg');
  await expect(panel(page)).toBeVisible();
  await expect(panel(page).getByRole('radio', { name: 'Anomaly scan' })).toHaveAttribute('aria-checked', 'true');
});

for (const { label, width, height } of [
  { label: 'desktop', width: 1440, height: 900 },
  { label: 'phone', width: 390, height: 844 },
]) {
  test(`at ${label} width a result does not scroll the page sideways and axe finds nothing serious`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width, height });
    await mockApi(page, { '/api/kg/detect': { body: DETECT } });
    await gotoDashboard(page, 'tab=kg');
    const p = panel(page);
    await field(p, 'Run').fill('run-1');
    await p.getByRole('button', { name: 'Scan' }).click();
    await expect(p.getByRole('table', { name: 'Unusual edges of run-1' })).toBeVisible();
    expect((await pageLevelOverflow(page)).offenders).toEqual([]);
    const results = await new AxeBuilder({ page }).analyze();
    const serious = results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
    expect(serious, JSON.stringify(serious.map((v) => [v.id, v.nodes.length]))).toEqual([]);
  });
}
