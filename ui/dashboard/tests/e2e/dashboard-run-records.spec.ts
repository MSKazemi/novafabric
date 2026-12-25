/**
 * Evidence → Records of a run → Frontier safety: what `nova safety control show`, `tripwire
 * list` and `signal list` print, read from the run record. Keyboard only, one bounded read and
 * no write, a refused read shown as that, and no sideways scroll at 1440 and 390 px.
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, mockApi } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';

const D = (c: string) => `sha256:${c.repeat(64)}`;
const RUN_ID = 'run-safety-1';
const PANEL = 'section[aria-labelledby="run-records-title"]';
const SECRET = 'SECRET-do-not-print';

const decision = (over: Record<string, unknown> = {}) => ({
  protocol: 'trusted_monitor', decision: 'accept', governed_action_ref: D('1'), monitor_ref: D('2'),
  verdict_source: 'control_protocol', verdict_ref: D('3'), ...over,
});

const RUN = {
  run_id: RUN_ID, capsule_path: '~/runs/run-safety-1', capsule_available: true,
  trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
  manifest: {
    run_id: RUN_ID,
    facets: {
      frontier_safety: {
        schema_version: '0.1.0',
        control_decisions: [
          decision(),
          decision({ protocol: 'defer_to_human', decision: 'defer', governed_action_ref: D('d'), guardrail_decision_ref: D('e') }),
          decision({ monitor_prompt: SECRET }),
        ],
        tripwire_triggers: [{
          indicator_id: 'cyber.autonomy.high', framework: 'anthropic_rsp', commitment_ref: D('4'),
          triggered_by_ref: D('5'), verdict_ref: 'https://evaluator.example.org/reports/2026/12/cyber-autonomy',
        }],
        deception_signal: { signal_type: 'alignment_faking', detector_ref: D('6'), evidence_digest: D('7'), verdict_ref: D('8') },
        sandbagging_record: {
          elicitation_regime: 'adversarial', declared_ceiling_ref: D('8'), observed_vs_declared: 'unknown', verdict_ref: D('9'),
        },
        autonomy_attempts: [{
          attempt_type: 'sandbox_escape', outcome: 'detected', report_ref: D('a'), attempt_count: 3,
          verdict_source: 'red_team', verdict_ref: D('b'),
        }],
        elicitation_record: { elicitation_effort: 'tool_augmented', elicitation_ref: D('c') },
      },
    },
  },
};

async function open(page: Page, run: { status?: number; body: unknown } = { body: RUN }) {
  await mockApi(page, { [`/api/runs/${RUN_ID}`]: run });
  await gotoDashboard(page, 'tab=evidence');
  await expect(page.getByRole('heading', { name: 'Records of a run (experimental)' })).toBeVisible();
}

async function tabTo(page: Page, name: string) {
  for (let i = 0; i < 40; i += 1) {
    await page.keyboard.press('Tab');
    const label = await page.evaluate(() => {
      const el = document.activeElement as HTMLInputElement | null;
      return el?.labels?.[0]?.textContent ?? el?.textContent ?? '';
    });
    if (label.startsWith(name)) return;
  }
  throw new Error(`${name} is not reachable with Tab`);
}

test('keyboard only: one read, the kind chosen, the three filters applied, no write', async ({ page }) => {
  await open(page);
  const calls: string[] = [];
  page.on('request', (r) => {
    const url = new URL(r.url());
    if (url.pathname.startsWith('/api/')) calls.push(`${r.method()} ${url.pathname}${url.search}`);
  });
  await page.getByLabel('ID of the run').focus();
  await page.keyboard.type(RUN_ID);
  await page.keyboard.press('Enter');
  const kinds = page.getByRole('radiogroup', { name: 'Kind of record' });
  await expect(kinds.getByRole('radio', { name: 'Media provenance none' })).toBeChecked();
  await tabTo(page, 'Media provenance');
  await page.keyboard.press('ArrowRight');
  await expect(kinds.getByRole('radio', { name: 'Frontier safety 8' })).toBeFocused();
  await expect(kinds.getByRole('radio', { name: 'Frontier safety 8' })).toBeChecked();

  const record = page.getByRole('region', { name: `Frontier safety of run ${RUN_ID}` });
  await expect(record.getByTestId('safety-summary'))
    .toHaveText('Recorded: 3 control-protocol decisions, 1 fired tripwire, 4 alignment-risk records.');
  await expect(record).toContainText('it never runs a control protocol, never computes a verdict');
  const control = record.getByRole('table', { name: 'Control-protocol decisions' });
  await expect(control.getByRole('row')).toHaveCount(3);
  await expect(record).toContainText('Entry 3 does not fit the record shape and is not shown.');
  await expect(page.locator('body')).not.toContainText(SECRET);

  await tabTo(page, 'Only the governed action');
  await page.keyboard.type(D('d'));
  await expect(control.getByRole('row')).toHaveCount(2);
  await expect(record.getByTestId('safety-command-control'))
    .toHaveText(`nova safety control show --capsule ~/runs/run-safety-1 --action ${D('d')}`);
  await tabTo(page, 'Framework');
  await page.keyboard.type('other');
  await expect(record).toContainText('Fired tripwires for this framework: 0 of 1.');
  await tabTo(page, 'Signal type');
  await page.keyboard.type('Autonomy');
  await expect(record.getByRole('table', { name: 'Autonomy attempts' })).toContainText('sandbox_escape');
  await expect(record.getByRole('table', { name: 'Deception signals' })).toHaveCount(0);
  await expect(record.getByTestId('safety-command-signal'))
    .toHaveText('nova safety signal list --capsule ~/runs/run-safety-1 --type autonomy');

  expect(calls).toEqual([`GET /api/runs/${RUN_ID}?limit=1`]);
});

test('a refused read is an error, never "nothing recorded"', async ({ page }) => {
  await open(page, { status: 403, body: { detail: 'not allowed' } });
  await page.getByLabel('ID of the run').fill(RUN_ID);
  await page.getByRole('button', { name: 'Read record' }).click();
  const panel = page.locator(PANEL);
  await expect(panel.getByRole('alert')).toBeVisible();
  await expect(panel).not.toContainText('This run recorded no');
  await expect(panel.getByRole('radiogroup')).toHaveCount(0);
});

for (const width of [1440, 390] as const) {
  test(`at ${width}px the records fit their panel, the page does not scroll sideways, axe finds nothing serious`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width, height: 900 });
    await open(page);
    await page.getByLabel('ID of the run').fill(RUN_ID);
    await page.getByRole('button', { name: 'Read record' }).click();
    await page.getByRole('radio', { name: /^Frontier safety/ }).click();
    const record = page.getByRole('region', { name: `Frontier safety of run ${RUN_ID}` });
    await expect(record.getByTestId('safety-summary')).toBeVisible();
    expect((await pageLevelOverflow(page)).offenders).toEqual([]);
    const spill = await record.evaluate((el) => Math.max(...[el, ...el.querySelectorAll('table')].map((n) => n.scrollWidth - n.clientWidth)));
    expect(spill).toBeLessThanOrEqual(1);
    // On a phone a row stacks and each value says its column; on a desktop the columns are side by side.
    const firstRow = record.getByRole('table', { name: 'Control-protocol decisions' }).getByRole('row').nth(1);
    const head = await firstRow.getByRole('rowheader').boundingBox();
    const cell = await firstRow.getByRole('cell').first().boundingBox();
    if (!head || !cell) throw new Error('the first row has no boxes');
    if (width === 390) {
      expect(cell.y).toBeGreaterThanOrEqual(head.y + head.height - 1);
      await expect(firstRow.getByRole('cell').first().getByText('Decision:')).toBeVisible();
    } else {
      expect(cell.x).toBeGreaterThanOrEqual(head.x + head.width - 1);
      await expect(firstRow.getByRole('cell').first().getByText('Decision:')).toBeHidden();
    }
    const sizes = await new AxeBuilder({ page }).include(PANEL).withRules(['target-size']).analyze();
    expect(sizes.violations.flatMap((v) => v.nodes.map((n) => n.target.join(' ')))).toEqual([]);
    const results = await new AxeBuilder({ page }).analyze();
    const serious = results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
    expect(serious, JSON.stringify(serious.map((v) => [v.id, v.nodes.length]))).toEqual([]);
  });
}
