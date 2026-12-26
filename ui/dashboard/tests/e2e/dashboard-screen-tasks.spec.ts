/**
 * The main task of the eval, provenance, consent and retention screens, measured with the keyboard only:
 * before (the command's form in the Commands tab) and after (the family's screen). "Actions"
 * counts each key press and each value typed; the time is that of this script, not of a person.
 * Both ways start at Home with the palette closed and end when the answer is on screen.
 */
import { test, expect, type Locator, type Page } from '@playwright/test';
import { gotoDashboard, mockApi, VERSION } from './fixtures/dashboard';

const WITH_READS = {
  ...VERSION,
  capabilities: [...VERSION.capabilities, ...VERSION.flag_dependent.filter((name) => name.startsWith('console_read_'))],
};
const RUN_ID = 'run-tasks-1';
const D = (c: string) => `sha256:${c.repeat(64)}`;
const answer = (result: unknown) => ({ body: { operation: 'x', result, truncated: false, warnings: [] } });

const receipt = {
  consent_id: 'consent-0001', subject_ref: 'human:fp:9f2c4a1b7e0d5638', purpose: 'dpv:ServiceProvision',
  action: ['dpv:Store'], given_at: '2026-12-01T09:00:00Z', withdrawable: true, receipt_digest: D('1'),
};
const manifestEntry = {
  bound_content_hash: D('a'), direction: 'input', manifest_kind: 'c2pa', manifest_digest: D('b'),
  bound_against: 'blob_bytes',
  verified: { active_manifest_ok: true, hard_binding_ok: true, cert_chain_ok: null, cert_chain_reason: 'no_offline_cert_chain_verifier' },
};
const RUN = {
  run_id: RUN_ID, capsule_path: '~/runs/run-tasks-1', capsule_available: true,
  trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
  manifest: {
    run_id: RUN_ID,
    facets: {
      conversation: { consent: [receipt] },
      media_provenance: { schema_version: '0.1.0', media_parts_scanned: 1, manifests_found: 1, entries: [manifestEntry] },
    },
  },
};

const RETENTION = {
  '/api/console/read/retention-status': answer({
    bindings: [{ binding_id: 'logs-30d', action: 'purge', due_now: 1, held: 0, due_now_refused: 0, excluded_capture_capsules: 0, next_due_at: null }],
  }),
  '/api/console/read/retention-plan': answer({
    due: [{ item_id: RUN_ID, binding_id: 'logs-30d', action: 'purge', outcome: 'dry-run' }], held: [],
    unknown_subjects: { unreadable_capsules: [], redaction_manifest_unreadable: [] },
  }),
};

const ROUTES = {
  ...RETENTION,
  '/api/version': { body: WITH_READS },
  [`/api/runs/${RUN_ID}`]: { body: RUN },
  '/api/console/read/eval-score-list': answer([
    { score_id: '01SCORE000000000000000000A', name: 'helpfulness', value: 0.82, source: 'judge', evaluator_id: 'judge-a' },
  ]),
  '/api/console/read/consent-verify': answer({
    status: 'ok', defects: [], binding: '',
    verdicts: [{ index: 0, consent_id: 'consent-0001', digest_matches: true, turn_resolves: null, duplicate_id: false, withdrawn: false }],
  }),
  '/api/console/read/provenance-verify': answer({
    entries: 1, unestablished: 0, honesty: '',
    verified: [{ bound_content_hash: D('a'), direction: 'input', bound_against: 'blob_bytes', not_rechecked: null, ...manifestEntry.verified }],
  }),
};

class Keyboard {
  actions = 0;

  constructor(private readonly page: Page) {}

  async press(key: string) {
    this.actions += 1;
    await this.page.keyboard.press(key);
  }

  async type(text: string) {
    this.actions += 1;
    await this.page.keyboard.type(text);
  }

  /** Press Tab until `target` has the focus, as a keyboard user does. */
  async tabTo(target: Locator) {
    for (let presses = 0; presses < 90; presses += 1) {
      if (await target.evaluate((el) => el === document.activeElement).catch(() => false)) return;
      await this.press('Tab');
    }
    throw new Error('not reachable with Tab');
  }

  /** Open the palette and take the entry that `query` puts first. */
  async palette(query: string, entry: RegExp) {
    await this.press('Control+k');
    await this.type(query);
    await expect(this.page.getByRole('option').first()).toHaveAccessibleName(entry);
    await this.press('Enter');
  }
}

interface Task {
  name: string;
  command: string;
  before: (k: Keyboard, page: Page) => Promise<void>;
  after: (k: Keyboard, page: Page) => Promise<void>;
}

/** The way there was before the screens: the command's form, filled and run. */
const byForm = (command: string, field = 'capsule', value = RUN_ID): Task['before'] => async (k, page) => {
  await k.palette('Commands', /^Commands/);
  const filter = page.getByRole('searchbox', { name: 'Filter commands' });
  await expect(filter).toBeVisible();
  await k.tabTo(filter);
  await k.type(command.replace('nova ', ''));
  await k.tabTo(page.getByRole('navigation', { name: 'Command list' }).getByRole('button', { name: new RegExp(`^${command}`) }).first());
  await k.press('Enter');
  await expect(page.getByRole('heading', { name: command, exact: true })).toBeVisible();
  await k.tabTo(page.locator(`#cmd-field-${field}`));
  await k.type(value);
  await k.tabTo(page.getByRole('button', { name: 'Run on the server' }));
  await k.press('Enter');
  await expect(page.getByRole('heading', { name: 'Result' })).toBeVisible();
};

/** Records of a run: the palette entry, the run id, Enter, the check. */
const byRecords = (entry: string, button: string, done: (page: Page) => Locator): Task['after'] => async (k, page) => {
  await k.palette(entry, new RegExp(entry));
  await expect(page.getByLabel('ID of the run')).toBeFocused();
  await k.type(RUN_ID);
  await k.press('Enter');
  const check = page.getByRole('button', { name: button });
  await expect(check).toBeVisible();
  await k.tabTo(check);
  await k.press('Enter');
  await expect(done(page)).toBeVisible();
};

const TASKS: Task[] = [
  {
    name: 'eval: the scores of a run',
    command: 'nova eval score list',
    before: byForm('nova eval score list'),
    after: async (k, page) => {
      await k.palette('Eval', /^Eval/);
      await expect(page.getByRole('heading', { name: 'Evaluation' })).toBeVisible();
      await k.tabTo(page.getByRole('combobox', { name: 'Run', exact: true }));
      await k.type(RUN_ID);
      await k.press('Enter');
      await expect(page.getByRole('region', { name: 'Scores', exact: true })).toContainText('1 score from 1 evaluator');
    },
  },
  {
    name: 'retention: what would apply act on',
    command: 'nova retention plan',
    before: byForm('nova retention plan', 'registry', 'prod'),
    after: async (k, page) => {
      await k.palette('Storage', /^Storage/);
      await expect(page.getByRole('heading', { name: 'Retention (experimental)' })).toBeVisible();
      await k.tabTo(page.getByRole('textbox', { name: 'Registry', exact: true }));
      await k.type('prod');
      await k.press('Enter');
      await expect(page.getByTestId('retention-verdict')).toContainText('Apply would act on 1 capsule');
    },
  },
  {
    name: 'provenance: do the bindings of a run hold',
    command: 'nova provenance verify',
    before: byForm('nova provenance verify'),
    after: byRecords('Media provenance', 'Verify bindings', (page) => page.getByText('The binding matched now')),
  },
  {
    name: 'consent: are the receipts of a run intact',
    command: 'nova consent verify',
    before: byForm('nova consent verify'),
    after: byRecords('Consent receipts', 'Verify receipts', (page) => page.getByText('All 1 receipt intact')),
  },
];

for (const task of TASKS) {
  for (const way of ['before', 'after'] as const) {
    test(`${task.name}, ${way}: keyboard only, actions and time`, async ({ page }) => {
      await mockApi(page, ROUTES);
      await gotoDashboard(page, 'tab=home');
      const keyboard = new Keyboard(page);
      const writes: string[] = [];
      page.on('request', (r) => {
        const path = new URL(r.url()).pathname;
        if (r.method() !== 'GET' && !path.startsWith('/api/console/read/')) writes.push(`${r.method()} ${path}`);
      });
      const started = Date.now();
      await task[way](keyboard, page);
      const line = `${task.name} | ${way} (${task.command}) | ${keyboard.actions} actions | ${Date.now() - started} ms`;
      console.log(`MEASURE ${line}`);
      test.info().annotations.push({ type: 'main task', description: line });
      expect(writes).toEqual([]);
    });
  }
}
