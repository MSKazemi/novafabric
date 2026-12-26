/**
 * Evidence → Records of a run → Conversation: the check of the consent receipts, which a server
 * started with `--console-read` runs (`nova consent verify`). Keyboard only from the run id to the
 * verdict, one read request and nothing that writes, a server without the check says so, and no
 * sideways scroll at 1440 and 390 px in both themes.
 */
import { test, expect, type Locator, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, mockApi, VERSION } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';

const RUN_ID = 'run-consent-1';
const D = (c: string) => `sha256:${c.repeat(64)}`;
const person = 'human:fp:9f2c4a1b7e0d5638';
const receipt = (id: string) => ({
  consent_id: id, subject_ref: person, purpose: 'dpv:ServiceProvision', action: ['dpv:Store'],
  given_at: '2026-12-01T09:00:00Z', withdrawable: true, receipt_digest: D('1'),
});
const RUN = {
  run_id: RUN_ID, capsule_path: '~/runs/run-consent-1', capsule_available: true,
  trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
  manifest: { run_id: RUN_ID, facets: { conversation: { consent: [receipt('consent-0001'), receipt('consent-0002')] } } },
};
const verdict = (index: number, id: string, digest: boolean, withdrawn = false) => ({
  index, consent_id: id, digest_matches: digest, turn_resolves: null, duplicate_id: false, withdrawn, ok: digest,
});
const CHECK = {
  operation: 'consent.verify',
  result: {
    status: 'defective',
    verdicts: [verdict(0, 'consent-0001', true), verdict(1, 'consent-0002', false, true)],
    defects: [], manifest_digest: D('9'), binding: 'The run record is not sealed.', notice: 'Record-only.',
  },
  truncated: false,
  warnings: [],
};
const WITH_READS = {
  ...VERSION,
  capabilities: [...VERSION.capabilities, ...VERSION.flag_dependent.filter((name) => name.startsWith('console_read_'))],
};

async function open(page: Page, serves: boolean) {
  await mockApi(page, {
    [`/api/runs/${RUN_ID}`]: { body: RUN },
    '/api/console/read/consent-verify': { body: CHECK },
    ...(serves ? { '/api/version': { body: WITH_READS } } : {}),
  });
  await gotoDashboard(page, 'tab=evidence');
  await expect(page.getByRole('heading', { name: 'Records of a run (experimental)' })).toBeVisible();
}

/** Press Tab until `target` has the focus, as a keyboard user does. */
async function tabTo(page: Page, target: Locator) {
  for (let presses = 0; presses < 60; presses += 1) {
    if (await target.evaluate((el) => el === document.activeElement)) return;
    await page.keyboard.press('Tab');
  }
  throw new Error('not reachable with Tab');
}

/** Type the run id, read the record and choose the Conversation kind, by keyboard. */
async function toConversation(page: Page) {
  await page.getByLabel('ID of the run').focus();
  await page.keyboard.type(RUN_ID);
  await page.keyboard.press('Enter');
  const kinds = page.getByRole('radiogroup', { name: 'Kind of record' });
  await expect(kinds).toBeVisible();
  await tabTo(page, kinds.getByRole('radio', { checked: true }));
  await page.keyboard.press('End');
  await page.keyboard.press('ArrowLeft');
  await expect(kinds.getByRole('radio', { name: 'Conversation 2' })).toBeChecked();
  return page.getByRole('region', { name: `Conversation records of run ${RUN_ID}` });
}

test('keyboard only: from the run id to the verdict, with one check and no write', async ({ page }) => {
  await open(page, true);
  const calls: string[] = [];
  page.on('request', (r) => {
    const url = new URL(r.url());
    if (url.pathname.startsWith('/api/')) calls.push(`${r.method()} ${url.pathname}${r.postData() ?? ''}`);
  });
  const started = Date.now();
  const record = await toConversation(page);
  await tabTo(page, record.getByRole('button', { name: 'Verify receipts' }));
  await page.keyboard.press('Enter');
  await expect(record.getByRole('status').filter({ hasText: 'receipts' }))
    .toContainText('1 of 2 receipts not intact · 1 withdrawn');
  // A button that is disabled while it runs hands the focus to the page body.
  await expect(record.getByRole('button', { name: 'Verify again' })).toBeFocused();
  // The task as a person does it: the run id, Enter, the kind, the button, Enter.
  test.info().annotations.push({ type: 'main task', description: `${Date.now() - started} ms in the browser script` });
  await expect(record.getByRole('list', { name: 'Receipts that are not intact' })).toContainText('consent-0002');
  await expect(record.getByRole('list', { name: 'Receipts that are not intact' }))
    .toContainText('the stored digest does not match the receipt');
  await expect(record).toContainText('The run record is not sealed.');
  expect(calls).toEqual([
    `GET /api/runs/${RUN_ID}`,
    `POST /api/console/read/consent-verify{"run_id":"${RUN_ID}"}`,
  ]);
});

test('a server without the check offers no button and says how to get it', async ({ page }) => {
  await open(page, false);
  const record = await toConversation(page);
  await expect(record.getByRole('button', { name: 'Verify receipts' })).toHaveCount(0);
  await expect(record.getByTestId('consent-check-unavailable')).toContainText('nova serve --experimental --console-read');
  await expect(record.getByTestId('conversation-command-consent-verify'))
    .toHaveText(`nova consent verify --capsule ~/runs/run-consent-1`);
});

for (const [width, height] of [[1440, 900], [390, 844]] as const) {
  for (const scheme of ['dark', 'light'] as const) {
    test(`the verdict fits ${width}px, ${scheme}`, async ({ page }, info) => {
      await page.setViewportSize({ width, height });
      await page.addInitScript((value) => localStorage.setItem('novafabric.theme', value), scheme);
      await page.emulateMedia({ colorScheme: scheme });
      await open(page, true);
      const record = await toConversation(page);
      await record.getByRole('button', { name: 'Verify receipts' }).click();
      const list = record.getByRole('list', { name: 'Receipts that are not intact' });
      await expect(list).toBeVisible();
      expect((await pageLevelOverflow(page)).offenders).toEqual([]);
      const results = await new AxeBuilder({ page }).include('section[aria-labelledby="run-records-title"]').analyze();
      expect(results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')).toEqual([]);
      await list.scrollIntoViewIfNeeded();
      await info.attach(`consent-check-${width}-${scheme}`, { body: await page.screenshot(), contentType: 'image/png' });
      await page.screenshot({ path: `${process.env.SHOTS ?? info.outputDir}/consent-check-${width}-${scheme}.png` });
    });
  }
}
