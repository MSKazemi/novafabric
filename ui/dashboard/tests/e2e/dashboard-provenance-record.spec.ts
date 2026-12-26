/**
 * Evidence → Records of a run → Media provenance: what `nova provenance show`, `output` and
 * `watermark show` print, read from the run record. Keyboard only, one bounded read and no
 * write, a refused read shown as that, and no sideways scroll at 1440 and 390 px.
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, mockApi } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';

const D = (c: string) => `sha256:${c.repeat(64)}`;
const RUN_ID = 'run-media-1';

const entry = (over: Record<string, unknown>, verified: Record<string, unknown> = {}) => ({
  bound_content_hash: D('a'), direction: 'input', manifest_kind: 'c2pa', manifest_digest: D('b'),
  bound_against: 'blob_bytes',
  verified: {
    active_manifest_ok: true, hard_binding_ok: true, cert_chain_ok: null,
    cert_chain_reason: 'no_offline_cert_chain_verifier', ...verified,
  },
  ...over,
});

const RUN = {
  run_id: RUN_ID, capsule_path: '~/runs/run-media-1', capsule_available: true,
  trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
  manifest: {
    run_id: RUN_ID,
    facets: {
      media_provenance: {
        schema_version: '0.1.0', media_parts_scanned: 4, manifests_found: 3,
        blob_refs_refused: ['../shared/frame-0001.png (leaves the capsule)'],
        entries: [
          entry({ signer: { subject: 'CN=Example Camera Signing, O=Example Imaging, C=DE' } }),
          entry({ bound_content_hash: D('c'), bound_against: 'recorded_hash' }, { hard_binding_ok: false }),
          entry({
            bound_content_hash: D('d'), direction: 'output', manifest_kind: 'content_credentials',
            producing_model: 'img-gen-v3', producing_run_id: RUN_ID, art50_marking_claimed: true,
            nf094_receipt_digest: D('e'),
          }, { hard_binding_ok: null }),
        ],
      },
      watermark_presence: {
        schema_version: '0.1.0', media_parts_scanned: 4,
        entries: [
          { bound_content_hash: D('d'), method: 'c2pa_soft_binding', present: true, source_of_claim: 'c2pa_manifest' },
          { bound_content_hash: D('a'), method: 'declared', present: null, source_of_claim: 'operator' },
        ],
      },
    },
  },
};

async function open(page: Page, run: { status?: number; body: unknown } = { body: RUN }) {
  await mockApi(page, { [`/api/runs/${RUN_ID}`]: run });
  await gotoDashboard(page, 'tab=evidence');
  await expect(page.getByRole('heading', { name: 'Records of a run (experimental)' })).toBeVisible();
}

test('keyboard only: one bounded read of the run record, no write, the stored result first', async ({ page }) => {
  await open(page);
  const calls: string[] = [];
  page.on('request', (r) => {
    const url = new URL(r.url());
    if (url.pathname.startsWith('/api/')) calls.push(`${r.method()} ${url.pathname}${url.search}`);
  });
  await page.getByLabel('ID of the run').focus();
  await page.keyboard.type(RUN_ID);
  await page.keyboard.press('Enter');
  const record = page.getByRole('region', { name: `Media provenance of run ${RUN_ID}` });
  await expect(record.getByTestId('provenance-verdict')).toHaveText('1 of 3 bindings failed when recorded');
  await expect(record).toContainText('Stored in the run record and not checked again here.');
  await expect(record).toContainText('It does not assert that content is authentic');
  const manifests = record.getByRole('table', { name: 'Manifests bound to content' });
  await expect(manifests.getByRole('row')).toHaveCount(4);
  await expect(manifests).toContainText('Hash binding did not match');
  await expect(manifests).toContainText('No hash binding declared');
  await expect(manifests).toContainText('Certificate chain not checked: no offline verifier');
  await expect(record.getByRole('table', { name: 'Output receipts' }).getByRole('row')).toHaveCount(2);
  await expect(record.getByRole('table', { name: 'Watermark claims' })).toContainText('Nothing claimed');
  await expect(record.getByRole('note').filter({ hasText: 'media file' })).toContainText('1 media file not read when the record was made.');
  await expect(record.getByTestId('provenance-command-show')).toHaveText('nova provenance show --capsule ~/runs/run-media-1');
  await expect(record.getByTestId('provenance-command-verify')).toHaveText('nova provenance verify --capsule ~/runs/run-media-1');
  // The manifest is whole in a one-line page: the records of a long run are not fetched.
  expect(calls).toEqual([`GET /api/runs/${RUN_ID}?limit=1`]);
});

test('a refused read is an error, never "no media provenance"', async ({ page }) => {
  await open(page, { status: 404, body: { detail: 'run not found' } });
  await page.getByLabel('ID of the run').fill(RUN_ID);
  await page.getByRole('button', { name: 'Read record' }).click();
  const panel = page.locator('section[aria-labelledby="run-records-title"]');
  await expect(panel.getByRole('alert')).toContainText('run not found');
  await expect(panel).not.toContainText('recorded no media provenance');
  await expect(panel.getByTestId('provenance-verdict')).toHaveCount(0);
});

test('a run without the record says so and how to look for manifests', async ({ page }) => {
  await open(page, { body: { ...RUN, manifest: { run_id: RUN_ID } } });
  await page.getByLabel('ID of the run').fill(RUN_ID);
  await page.getByRole('button', { name: 'Read record' }).click();
  const panel = page.locator('section[aria-labelledby="run-records-title"]');
  await expect(panel).toContainText('This run recorded no media provenance.');
  await expect(panel.getByTestId('provenance-command-bind')).toHaveText('nova provenance bind --capsule ~/runs/run-media-1');
});

for (const width of [1440, 390] as const) {
  test(`at ${width}px the record fits its panel, the page does not scroll sideways, axe finds nothing serious`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width, height: 900 });
    await open(page);
    await page.getByLabel('ID of the run').fill(RUN_ID);
    await page.getByRole('button', { name: 'Read record' }).click();
    const record = page.getByRole('region', { name: `Media provenance of run ${RUN_ID}` });
    await expect(record.getByTestId('provenance-verdict')).toBeVisible();
    expect((await pageLevelOverflow(page)).offenders).toEqual([]);
    const spill = await record.evaluate((el) => {
      const wide = [el, ...el.querySelectorAll('table')].map((n) => n.scrollWidth - n.clientWidth);
      return Math.max(...wide);
    });
    expect(spill).toBeLessThanOrEqual(1);
    // On a phone a row stacks (the content, then what is stored about it); on a desktop the two are side by side.
    const firstRow = record.getByRole('table', { name: 'Manifests bound to content' }).getByRole('row').nth(1);
    const head = await firstRow.getByRole('rowheader').boundingBox();
    const cell = await firstRow.getByRole('cell').boundingBox();
    if (!head || !cell) throw new Error('the first row has no boxes');
    if (width === 390) expect(cell.y).toBeGreaterThanOrEqual(head.y + head.height - 1);
    else expect(cell.x).toBeGreaterThanOrEqual(head.x + head.width - 1);
    await expect(record.getByRole('table', { name: 'Manifests bound to content' }).getByRole('columnheader')).toHaveCount(2);
    const sizes = await new AxeBuilder({ page }).include('section[aria-labelledby="run-records-title"]').withRules(['target-size']).analyze();
    expect(sizes.violations.flatMap((v) => v.nodes.map((n) => n.target.join(' ')))).toEqual([]);
    const results = await new AxeBuilder({ page }).analyze();
    const serious = results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
    expect(serious, JSON.stringify(serious.map((v) => [v.id, v.nodes.length]))).toEqual([]);
  });
}
