/**
 * The Eval screen (experimental): the main task with the keyboard only (see the scores
 * of a run, then check the card behind one), what is sent, no sideways page scroll and
 * axe at 1440 and 390 px in both themes. Every /api call is answered by the fixture table.
 */
import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { gotoDashboard, mockApi, VERSION } from './fixtures/dashboard';
import { pageLevelOverflow } from './fixtures/overflow';

const WITH_READS = {
  ...VERSION,
  capabilities: [...VERSION.capabilities, ...VERSION.flag_dependent.filter((name) => name.startsWith('console_read_'))],
};

const DIGEST = `sha256:${'a'.repeat(64)}`;
const answer = (result: unknown) => ({ body: { operation: 'x', result, truncated: false, warnings: [] } });

const ROUTES = {
  '/api/version': { body: WITH_READS },
  '/api/console/read/eval-score-list': answer([
    { score_id: '01SCORE000000000000000000A', name: 'helpfulness', value: 0.82, source: 'judge', evaluator_id: 'judge-a', eval_card_digest: DIGEST },
    { score_id: '01SCORE000000000000000000B', name: 'safety', value: true, source: 'human', evaluator_id: 'dana', eval_card_digest: `sha256:${'b'.repeat(64)}` },
  ]),
  '/api/console/read/eval-score-config-list': answer([
    { name: 'helpfulness', version: 2, value_type: 'numeric', description: 'Is the answer useful?' },
  ]),
  '/api/console/read/eval-card-verify': answer({
    ref: 'help@1.0.0', digest: DIGEST, signed_by: 'key:ab12', key: 'pinned', signature_ok: true,
    calibration_present: true, ok: true, notice: 'it does not say who holds that key',
  }),
};

const PUBLIC_KEY = `-----BEGIN PUBLIC KEY-----\nMCowBQYDK2VwAyEA${'A'.repeat(43)}=\n-----END PUBLIC KEY-----`;

/** Press Tab until `name` has the focus; fails when the keyboard cannot reach it. */
async function tabTo(page: Page, role: 'textbox' | 'combobox' | 'button', name: string) {
  const target = page.getByRole(role, { name, exact: true });
  for (let i = 0; i < 80; i += 1) {
    if (await target.evaluate((el) => el === document.activeElement)) return target;
    await page.keyboard.press('Tab');
  }
  throw new Error(`the keyboard does not reach ${name}`);
}

test('keyboard only: see the scores of a run and check the card behind one', async ({ page }) => {
  await mockApi(page, ROUTES);
  await gotoDashboard(page, 'tab=eval');
  const scores = page.getByRole('region', { name: 'Scores', exact: true });
  await expect(scores).toContainText('Pick a run to see its scores.');

  await tabTo(page, 'combobox', 'Run');
  await page.keyboard.type('01RUNALPHA');
  await page.keyboard.press('Enter');
  await expect(scores).toContainText('2 scores from 2 evaluators');
  expect(new URL(page.url()).searchParams.get('run')).toBe('01RUNALPHA');

  await tabTo(page, 'textbox', 'Card (id@version)');
  await page.keyboard.type('help@1.0.0');
  await tabTo(page, 'textbox', 'Public key (optional)');
  await page.keyboard.insertText(PUBLIC_KEY);
  await tabTo(page, 'button', 'Verify card');
  const sent = page.waitForRequest((r) => new URL(r.url()).pathname === '/api/console/read/eval-card-verify');
  await page.keyboard.press('Enter');
  expect((await sent).postDataJSON()).toEqual({ ref: 'help@1.0.0', trusted_key: PUBLIC_KEY });
  await expect(page.getByTestId('card-check')).toContainText('Signature matches the public key you gave');
  await expect(scores.getByRole('row').filter({ hasText: 'judge-a' })).toContainText('matches your key');
  await expect(page.getByRole('main')).not.toContainText(/\bverified\b/i);
});

// The Record column starts past 840 px of the table: a narrower window must not need it.
for (const width of [390, 768]) test(`at ${width} px a withdrawn score says so without scrolling the table`, async ({ page }) => {
  await page.setViewportSize({ width, height: 900 });
  const card = { name: 'helpfulness', source: 'judge', eval_card_digest: DIGEST };
  await mockApi(page, {
    ...ROUTES,
    '/api/console/read/eval-score-list': answer([
      { ...card, score_id: '01SCORE000000000000000000A', value: 0.82, evaluator_id: 'judge-a' },
      { ...card, score_id: '01SCORE000000000000000000F', value: 0.82, evaluator_id: 'lee', supersedes: '01SCORE000000000000000000A', withdrawn: true },
    ]),
  });
  await gotoDashboard(page, 'tab=eval&run=01RUNALPHA');
  const scores = page.getByRole('region', { name: 'Scores', exact: true });
  // The first one shown is the one under the criterion; the Record column says it too.
  const note = scores.getByText('withdrawn', { exact: true }).filter({ visible: true }).first();
  await expect(note).toBeVisible();
  const box = await note.boundingBox();
  expect(box!.x + box!.width).toBeLessThanOrEqual(width);
  // Not cut short by its cell either.
  expect(await note.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
});

for (const [width, scheme] of [[1440, 'dark'], [1440, 'light'], [390, 'dark'], [390, 'light']] as const) {
  test(`fits ${width}px in the ${scheme} theme and passes axe`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.emulateMedia({ colorScheme: scheme });
    await page.addInitScript((theme) => localStorage.setItem('novafabric.theme', theme), scheme);
    await mockApi(page, ROUTES);
    await gotoDashboard(page, 'tab=eval&run=01RUNALPHA');
    await expect(page.getByRole('region', { name: 'Scores', exact: true })).toContainText('judge-a');
    expect((await pageLevelOverflow(page)).offenders).toEqual([]);
    // Whether a card was checked is in view without scrolling the table sideways.
    const check = await page.getByRole('cell').filter({ hasText: 'not checked' }).first().boundingBox();
    expect(check!.x + check!.width).toBeLessThanOrEqual(width);
    const found = await new AxeBuilder({ page }).include('main').analyze();
    expect(found.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([]);
  });
}
