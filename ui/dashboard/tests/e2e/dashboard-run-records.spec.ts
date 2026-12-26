/**
 * Evidence → Records of a run → Frontier safety, Embodied, Science, Conversation and Trust and
 * liability: what `nova safety control show`, `tripwire list`, `signal list`, `nova embodied odd
 * show`, `sim2real show`, `teleop list`, `timing show`, `nova science lab show`, `instrument show`,
 * `nova consent show`, `nova hitl context show`, `handoff list`, `nova model chain show`,
 * `nova trust-path show` and `nova insurance liability show` print, read from the run record.
 * Keyboard only, one bounded read and no write, a refused read shown as that, and no sideways
 * scroll at 1440 and 390 px.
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

const EMBODIED = {
  odd: {
    odd_ref: D('a'),
    excursions: [
      { condition: 'fog', observed: 'visibility<40m', ts: '2026-12-25T10:00:01Z', in_odd: false },
      { condition: 'night', observed: 'illuminance<1lx', ts: '2026-12-25T10:00:02Z' },
    ],
    verdict: null,
  },
  sim2real: { sim_env_ref: D('2'), deployment_run_id: RUN_ID, unbound: true },
  teleop: [
    { direction: 'autonomy_to_human', operator_ref: 'operator:fp:0123456789abcdef', trigger: 'odd_exit', latency_ms: 850, ts: '2026-12-25T10:00:01Z' },
    { direction: 'human_to_autonomy', operator_ref: 'operator:fp:0123456789abcdef', trigger: 'operator_release', latency_ms: 120, ts: '2026-12-25T10:00:09Z' },
    { direction: 'autonomy_to_human', operator_ref: `${SECRET}@example.org`, trigger: 'odd_exit', latency_ms: 1, ts: '2026-12-25T10:00:10Z' },
  ],
  timing: [
    { clock_domain: 'ptp-0', source: 'ptp', offset_ms: 0.25, max_observed_latency_ms: 12 },
    { clock_domain: 'gps/ubx', source: 'gps', max_observed_latency_ms: 30 },
  ],
};

const instrument = (id: string, digest: string) => ({
  instrument_id: id, instrument_class: 'mass spectrometer', firmware_digest: D('5'), calibration_ref: D('6'),
  calibration_timestamp: '2026-12-01T08:00:00Z', manufacturer_ref: 'vendor:acme-analytical-instruments', record_digest: D(digest),
});

const SCIENCE = {
  lab_experiment: {
    lab_kind: 'self_driving', protocol_ref: D('1'), instrument_refs: [D('a'), D('b')], run_id: 'LAB-2026-000123',
    sim_to_real: 'real', outcome_digest: D('2'), started_at: '2026-12-25T10:00:00+00:00', experiment_digest: D('4'),
  },
  instrument_provenance: [
    instrument('spectrometer-01', 'a'), instrument('balance-02', 'b'),
    { ...instrument('sensor-03', 'c'), operator_token: SECRET },
  ],
};

const person = 'human:fp:9f2c4a1b7e0d5638';
const receipt = (turnRef: string) => ({
  turn_ref: turnRef, decision: 'approve', reason: 'risk_within_tolerance', decided_by: person, context_root: D('4'),
  decided_at: '2026-12-01T09:02:00Z', nf086_approval_ref: D('5'),
  shown_context: [
    { item_kind: 'diff', item_digest: D('2'), rendered_at: '2026-12-01T09:01:00Z' },
    { item_kind: 'risk_note', item_digest: D('3'), rendered_at: '2026-12-01T09:01:00Z' },
  ],
});

const CONVERSATION = {
  turns: [{ turn_id: 't2', author: person, role: 'human', content_digest: D('7'), at: '2026-12-01T09:00:30Z' }],
  consent: [
    {
      consent_id: 'consent-0001', subject_ref: person, purpose: 'dpv:ServiceProvision', action: ['dpv:Store', 'dpv:Analyse'],
      given_at: '2026-12-01T09:00:00Z', expiry: '2027-12-01T09:00:00Z', withdrawable: true, receipt_digest: D('1'),
    },
    { consent_id: 'consent-0002', subject_ref: `human:${SECRET}@example.org`, purpose: SECRET },
  ],
  decision_context: [receipt('t2'), receipt('turn-2026-12-01-escalation-000017')],
  handoff: [{
    turn_ref: 't2', from_party: 'agent:spiffe://nova.example.org/agents/refunds-assistant', to_party: person,
    at: '2026-12-01T09:03:00Z', scope: ['refund_decision'], reason: 'over_limit', sig: `ed25519:${'A'.repeat(86)}`,
    signer: person, signer_key: `ed25519:${'b'.repeat(64)}`, run_id: RUN_ID,
  }],
};

const MODEL_PROVENANCE = {
  model_id: 'registry.example.org/refunds/assistant-8b-instruct', operator_note: SECRET,
  checkpoint_chain: [
    { stage: 'base', checkpoint_id: 'base-8b', checkpoint_digest: D('1') },
    { stage: 'continued_pretrain', checkpoint_id: 'domain-pretrain-2026-11-30-rollout-000017', checkpoint_digest: D('2'), parent: D('1') },
    { stage: 'merged', checkpoint_id: 'merge-v3', checkpoint_digest: D('3'), parent: [D('1'), D('2')] },
  ],
  checkpoint_chain_head: D('4'),
};

const trustHop = (from: string, to: string) => ({
  from_org: from, to_org: to, statement_digest: D('5'), anchor_digest: D('6'), signature: 'AAAA', subject_public_key: 'BBBB',
  max_path_length: 1,
});

const TRUST_PATH = [
  trustHop('org:alpha', 'spiffe://beta.example.org/federation/evidence-exchange'),
  trustHop('spiffe://beta.example.org/federation/evidence-exchange', 'org:gamma'),
];

const LIABILITY = [
  { role: 'principal', party_ref: D('b'), label: SECRET },
  { role: 'model_provider', party_ref: D('c'), acted_as_ref: D('b'), basis_ref: D('d'), contribution_marker: 'disputed' },
];

const RUN = {
  run_id: RUN_ID, capsule_path: '~/runs/run-safety-1', capsule_available: true,
  trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
  manifest: {
    run_id: RUN_ID,
    facets: {
      model_provenance: MODEL_PROVENANCE,
      federation: { trust_path: TRUST_PATH },
      risk_transfer: { liability_chain: LIABILITY },
      conversation: CONVERSATION,
      embodied: EMBODIED,
      science_provenance: SCIENCE,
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

test('keyboard only: the embodied records and the direction filter, with one read and no write', async ({ page }) => {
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
  await expect(kinds).toBeVisible();
  await tabTo(page, 'Media provenance');
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  await expect(kinds.getByRole('radio', { name: 'Embodied 7' })).toBeFocused();
  await expect(kinds.getByRole('radio', { name: 'Embodied 7' })).toBeChecked();

  const record = page.getByRole('region', { name: `Embodied records of run ${RUN_ID}` });
  await expect(record.getByTestId('embodied-summary')).toHaveText(
    'Recorded: an ODD record with 2 excursions, a sim-to-real binding, 3 teleoperation handoffs, timing for 2 clock domains.',
  );
  await expect(record).toContainText("the safety judgement is the operator's assurance case.");
  const handoffs = record.getByRole('table', { name: 'Teleoperation handoffs' });
  await expect(handoffs.getByRole('row')).toHaveCount(3);
  await expect(record).toContainText('Entry 3 does not fit the record shape and is not shown.');
  await expect(page.locator('body')).not.toContainText(SECRET);
  await expect(record).toContainText('This page checks nothing.');

  await tabTo(page, 'Direction of the handoff');
  await page.keyboard.type('human');
  await expect(handoffs.getByRole('row')).toHaveCount(2);
  await expect(record.getByTestId('embodied-command-teleop-list'))
    .toHaveText('nova embodied teleop list --capsule ~/runs/run-safety-1 --direction human_to_autonomy');

  expect(calls).toEqual([`GET /api/runs/${RUN_ID}?limit=1`]);
});

test('keyboard only: the lab records and the commands to copy, with one read and no write', async ({ page }) => {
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
  await expect(kinds).toBeVisible();
  await tabTo(page, 'Media provenance');
  await page.keyboard.press('End');
  await page.keyboard.press('ArrowLeft');
  await page.keyboard.press('ArrowLeft');
  await expect(kinds.getByRole('radio', { name: 'Science 4' })).toBeFocused();
  await expect(kinds.getByRole('radio', { name: 'Science 4' })).toBeChecked();

  const record = page.getByRole('region', { name: `Science records of run ${RUN_ID}` });
  await expect(record.getByTestId('science-summary')).toHaveText('Recorded: a lab experiment, 3 instrument records.');
  await expect(record).toContainText('It never dispatches to, schedules or controls a lab or instrument');
  await expect(record.getByRole('table', { name: 'Lab experiment' })).toContainText('LAB-2026-000123');
  await expect(record.getByRole('table', { name: 'Instruments' }).getByRole('row')).toHaveCount(3);
  await expect(record).toContainText('Entry 3 does not fit the record shape and is not shown.');
  await expect(page.locator('body')).not.toContainText(SECRET);
  await expect(record).toContainText('This page checks nothing');
  await expect(record.getByTestId('science-command-lab-verify'))
    .toHaveText('nova science lab verify --capsule ~/runs/run-safety-1');
  await expect(record.getByTestId('science-command-receipt-verify'))
    .toHaveText('nova science receipt verify --capsule ~/runs/run-safety-1');

  expect(calls).toEqual([`GET /api/runs/${RUN_ID}?limit=1`]);
});

test('keyboard only: the conversation records and the deciding turn, with one read and no write', async ({ page }) => {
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
  await expect(kinds).toBeVisible();
  await tabTo(page, 'Media provenance');
  await page.keyboard.press('End');
  await page.keyboard.press('ArrowLeft');
  await expect(kinds.getByRole('radio', { name: 'Conversation 5' })).toBeFocused();
  await expect(kinds.getByRole('radio', { name: 'Conversation 5' })).toBeChecked();

  const record = page.getByRole('region', { name: `Conversation records of run ${RUN_ID}` });
  await expect(record.getByTestId('conversation-summary'))
    .toHaveText('Recorded: 2 consent receipts, 2 decision-context receipts, 1 handoff.');
  await expect(record).toContainText('It does not adjudicate the decision');
  await expect(record.getByRole('table', { name: 'Consent receipts' }).getByRole('row')).toHaveCount(2);
  await expect(record).toContainText('Entry 2 does not fit the record shape and is not shown.');
  await expect(page.locator('body')).not.toContainText(SECRET);
  const receipts = record.getByRole('table', { name: 'Decision-context receipts' });
  await expect(receipts.getByRole('row')).toHaveCount(3);

  await tabTo(page, 'Deciding turn');
  await page.keyboard.type('t2');
  await expect(receipts.getByRole('row')).toHaveCount(2);
  await expect(record.getByTestId('conversation-command-context-show'))
    .toHaveText('nova hitl context show --capsule ~/runs/run-safety-1 --turn t2');
  await page.keyboard.type('9');
  await expect(record).toContainText('No decision-context receipt for turn t29.');
  await expect(record).toContainText('This page does not check a signed attestation');
  await expect(record.getByTestId('conversation-command-consent-verify'))
    .toHaveText('nova consent verify --capsule ~/runs/run-safety-1');
  await expect(record.getByTestId('conversation-command-context-verify'))
    .toHaveText('nova hitl context verify --capsule ~/runs/run-safety-1');

  expect(calls).toEqual([`GET /api/runs/${RUN_ID}?limit=1`]);
});

test('keyboard only: the trust and liability records and the commands to copy, with one read and no write', async ({ page }) => {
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
  await expect(kinds).toBeVisible();
  await tabTo(page, 'Media provenance');
  await page.keyboard.press('End');
  await expect(kinds.getByRole('radio', { name: 'Trust and liability 7' })).toBeFocused();
  await expect(kinds.getByRole('radio', { name: 'Trust and liability 7' })).toBeChecked();

  const record = page.getByRole('region', { name: `Trust and liability records of run ${RUN_ID}` });
  await expect(record.getByTestId('trust-summary'))
    .toHaveText('Recorded: a checkpoint chain of 3 hops, a trust path of 2 hops, a liability chain of 2 entries.');
  await expect(record).toContainText('NovaFabric does not assign fault, decide coverage');
  await expect(record).toContainText('UNVERIFIED');
  await expect(record.getByRole('table', { name: 'Checkpoint chain' }).getByRole('row')).toHaveCount(4);
  await expect(record.getByRole('table', { name: 'Trust path' }).getByRole('row')).toHaveCount(3);
  await expect(record.getByRole('table', { name: /^Liability-attribution chain/ }).getByRole('row')).toHaveCount(3);
  await expect(page.locator('body')).not.toContainText(SECRET);
  await expect(record).toContainText('This page checks nothing');
  await expect(record.getByTestId('trust-command-chain-verify'))
    .toHaveText('nova model chain verify --capsule ~/runs/run-safety-1');
  await expect(record.getByTestId('trust-command-path-verify'))
    .toHaveText('nova trust-path verify --capsule ~/runs/run-safety-1 --anchor <anchor>');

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

const KINDS = [
  { kind: 'Frontier safety', region: 'Frontier safety', summary: 'safety-summary', table: 'Control-protocol decisions', cell: 'Decision:' },
  { kind: 'Embodied', region: 'Embodied records', summary: 'embodied-summary', table: 'Teleoperation handoffs', cell: 'Direction:' },
  { kind: 'Science', region: 'Science records', summary: 'science-summary', table: 'Instruments', cell: 'Firmware:' },
  { kind: 'Conversation', region: 'Conversation records', summary: 'conversation-summary', table: 'Accountability handoffs', cell: 'From:' },
  { kind: 'Trust and liability', region: 'Trust and liability records', summary: 'trust-summary', table: 'Trust path', cell: 'From organisation:' },
];

for (const width of [1440, 390] as const) for (const k of KINDS) {
  test(`at ${width}px the ${k.kind.toLowerCase()} records fit their panel, the page does not scroll sideways, axe finds nothing serious`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width, height: 900 });
    await open(page);
    await page.getByLabel('ID of the run').fill(RUN_ID);
    await page.getByRole('button', { name: 'Read record' }).click();
    await page.getByRole('radio', { name: new RegExp(`^${k.kind}`) }).click();
    const record = page.getByRole('region', { name: `${k.region} of run ${RUN_ID}` });
    await expect(record.getByTestId(k.summary)).toBeVisible();
    expect((await pageLevelOverflow(page)).offenders).toEqual([]);
    const spill = await record.evaluate((el) => Math.max(...[el, ...el.querySelectorAll('table')].map((n) => n.scrollWidth - n.clientWidth)));
    expect(spill).toBeLessThanOrEqual(1);
    // Every kind of record stays in sight in the chooser.
    expect(await page.getByRole('radiogroup').evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    // On a phone a row stacks and each value says its column; on a desktop the columns are side by side.
    const firstRow = record.getByRole('table', { name: k.table }).getByRole('row').nth(1);
    const head = await firstRow.getByRole('rowheader').boundingBox();
    const cell = await firstRow.getByRole('cell').first().boundingBox();
    if (!head || !cell) throw new Error('the first row has no boxes');
    if (width === 390) {
      expect(cell.y).toBeGreaterThanOrEqual(head.y + head.height - 1);
      await expect(firstRow.getByRole('cell').first().getByText(k.cell)).toBeVisible();
    } else {
      expect(cell.x).toBeGreaterThanOrEqual(head.x + head.width - 1);
      await expect(firstRow.getByRole('cell').first().getByText(k.cell)).toBeHidden();
    }
    const sizes = await new AxeBuilder({ page }).include(PANEL).withRules(['target-size']).analyze();
    expect(sizes.violations.flatMap((v) => v.nodes.map((n) => n.target.join(' ')))).toEqual([]);
    const results = await new AxeBuilder({ page }).analyze();
    const serious = results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
    expect(serious, JSON.stringify(serious.map((v) => [v.id, v.nodes.length]))).toEqual([]);
  });
}
