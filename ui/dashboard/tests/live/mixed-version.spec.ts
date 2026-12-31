/**
 * The dashboard of one release with the server of another, both real: the published
 * 0.122.0 wheel and this checkout. Two `nova serve` processes run over stores of
 * different sizes. For a mixed pair, the page and its files come from one server and
 * every `/api/` and `/v1/` call goes to the other, as for a tab or a cached page that
 * outlives an upgrade.
 *
 * What a mixed pair shows is compared with the same dashboard on its own server: a
 * refused call, a view that crashes, stays empty or keeps loading, or a value like `NaN`
 * that only the mixed pair has is an incompatibility, and fails with its view's name.
 *
 * Run only when NOVA_E2E_OLD_PYTHON names an interpreter with the old release installed
 * (docs/developer-guide.md, "Two releases together"); CI has none, so there it is
 * skipped, with NOVA_E2E_REQUIRED too. Not covered: the topology viewer.
 */
import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test, expect, type Page } from '@playwright/test';
import { DASHBOARD_TAB_IDS } from '../e2e/fixtures/network';
import { seedConnection, skipReason, startServer, type LiveServer } from './serve-fixture';

const OLD_RELEASE = '0.122.0';
const OLD_CONTRACT = '1.7';
const oldPython = process.env.NOVA_E2E_OLD_PYTHON ?? '';
const cannotRun = skipReason();
if (oldPython && cannotRun !== null) {
  throw new Error(`the mixed-version check was asked for but cannot run: ${cannotRun}`);
}
const reason = oldPython
  ? null
  : `NOVA_E2E_OLD_PYTHON is not set (an interpreter with novafabric[serve]==${OLD_RELEASE})`;

/** The contract this checkout's dashboard is built for (`info.x-nova-api-contract`). */
const NEW_CONTRACT = /^\s*x-nova-api-contract: '([\d.]+)'$/m.exec(readFileSync(
  resolve(dirname(fileURLToPath(import.meta.url)), '../../../../api/openapi-dashboard.yaml'), 'utf8',
))?.[1] ?? 'not found in api/openapi-dashboard.yaml';

interface Release {
  server: LiveServer;
  version: string;
  contract: string;
  runs: number;
  failed: number;
}

/** Different sizes, so a count taken from the other store is a wrong count here. */
const SEED = { old: { runs: 3, failed: 1 }, current: { runs: 5, failed: 2 } };

let old: Release;
let current: Release;
const mixed = [
  { title: `${OLD_RELEASE} dashboard, current server`, ui: () => old, api: () => current },
  { title: `current dashboard, ${OLD_RELEASE} server`, ui: () => current, api: () => old },
];

async function start(name: string, seed: { runs: number; failed: number }, outputDir: string, python?: string): Promise<Release> {
  const server = await startServer(seed.runs, {
    python, failing: seed.failed, logFile: join(outputDir, `nova-serve-${name}.log`),
  });
  const res = await fetch(`${server.base}/api/version`, { headers: { Authorization: `Bearer ${server.token}` } });
  const { version, api_contract: contract } = await res.json() as { version: string; api_contract: string };
  return { server, version, contract, ...seed };
}

/** The dashboard's own paths; everything else is the API. */
const UI_PATH = /^\/(?:$|dashboard(?:\/|$)|_astro\/|favicon\.svg$)/;

/** Answer the dashboard's own paths on `api`'s origin from the release `ui()` names. */
async function useDashboardOf(page: Page, ui: () => Release, api: Release): Promise<void> {
  await seedConnection(page, api.server);
  await page.route((url) => url.origin === api.server.base && UI_PATH.test(url.pathname), async (route) => {
    const { pathname, search } = new URL(route.request().url());
    const answer = await route.fetch({ url: `${ui().server.base}${pathname}${search}`, headers: { accept: '*/*' } });
    await route.fulfill({ response: answer });
  });
}

const open = (page: Page, api: Release, query: string) => page.goto(`${api.server.base}/dashboard?${query}`);

/** Wait, within a bound, until the view has stopped asking and loading. */
async function settle(page: Page): Promise<void> {
  // The run stream keeps a request open on some views, so "idle" may never come there.
  await page.waitForLoadState('networkidle', { timeout: 4_000 }).catch(() => undefined);
  await expect.poll(async () => LOADING.test(await viewText(page)), { timeout: 6_000 })
    .toBe(false).catch(() => undefined);
}

const LOADING = /loading ?(?:…|\.\.\.)|Checking what this server serves/i;
const NOT_A_VALUE = /\bNaN\b|\bundefined\b|\[object Object\]|Invalid Date/g;

/** The view's text, without the notice that is above every view of a mixed pair. */
async function viewText(page: Page): Promise<string> {
  return page.getByRole('main').evaluate((main) => {
    const copy = main.cloneNode(true) as HTMLElement;
    copy.querySelectorAll('[data-testid="version-notice"], [data-testid="version-announcement"], h1, script, style')
      .forEach((el) => el.remove());
    // Text nodes joined by a space: `textContent` alone would run a label into its value.
    const texts = document.createTreeWalker(copy, NodeFilter.SHOW_TEXT);
    const parts: string[] = [];
    while (texts.nextNode()) parts.push(texts.currentNode.textContent ?? '');
    return parts.join(' ').replace(/\s+/g, ' ').trim();
  });
}

/** What is wrong with the view on screen, in words that do not depend on the store. */
async function symptoms(page: Page): Promise<string[]> {
  const text = await viewText(page);
  const found: string[] = [];
  if (/view hit an error/i.test(text)) found.push(`crashed: ${text.slice(0, 200)}`);
  if (text.length < 40) found.push(`empty: "${text}"`);
  if (LOADING.test(text)) found.push('still loading');
  for (const value of new Set(text.match(NOT_A_VALUE) ?? [])) found.push(`shows ${value}`);
  return found;
}

/** `/api/runs/<id>/trace` for every id, so that two stores can be compared. */
const shape = (path: string) => path.split('/').map((part) => (/\d/.test(part) && part.length > 6 ? ':id' : part)).join('/');

/** Record refused calls and script errors under the name of the view they belong to. */
function listen(page: Page): { at: (view: string) => void; found: Set<string> } {
  const found = new Set<string>();
  let view = '';
  page.on('pageerror', (e) => found.add(`${view}: script error: ${e.message}`));
  page.on('response', (r) => {
    if (r.status() >= 400) found.add(`${view}: HTTP ${r.status()} ${r.request().method()} ${shape(new URL(r.url()).pathname)}`);
  });
  return { at: (name) => { view = name; }, found };
}

/** Open every view by its link, and every view of one run; what was wrong, per view. */
async function walk(page: Page, ui: Release, api: Release): Promise<Set<string>> {
  await useDashboardOf(page, () => ui, api);
  const seen = listen(page);
  const look = async (view: string) => {
    await settle(page);
    for (const s of await symptoms(page)) seen.found.add(`${view}: ${s}`);
  };
  for (const tab of DASHBOARD_TAB_IDS) {
    seen.at(tab);
    await open(page, api, `tab=${tab}`);
    await expect(page.getByRole('main'), tab).toBeVisible();
    await look(tab);
  }
  const runId = await firstRun(api);
  seen.at('run');
  await open(page, api, `tab=runs&run=${encodeURIComponent(runId)}`);
  const views = page.getByLabel('Run detail view').getByRole('tab');
  await expect(views.first()).toBeVisible();
  for (const [i, name] of (await views.allInnerTexts()).entries()) {
    seen.at(`run ${name}`);
    await views.nth(i).click();
    await page.waitForTimeout(300); // the page is already "idle": let the view start asking
    await look(`run ${name}`);
  }
  return seen.found;
}

async function firstRun(api: Release): Promise<string> {
  const res = await fetch(`${api.server.base}/api/runs?limit=1`, {
    headers: { Authorization: `Bearer ${api.server.token}` },
  });
  const { runs } = await res.json() as { runs: Array<{ run_id: string }> };
  return runs[0].run_id;
}

test.describe('one release\'s dashboard with another release\'s server', () => {
  test.skip(reason !== null, reason ?? '');

  test.beforeAll(async ({}, testInfo) => {
    test.setTimeout(600_000);
    old = await start('old', SEED.old, testInfo.project.outputDir, oldPython);
    current = await start('current', SEED.current, testInfo.project.outputDir);
  });
  test.afterAll(async () => {
    await old?.server.stop();
    await current?.server.stop();
  });

  test('the two servers are the two releases', () => {
    expect([old.version, old.contract]).toEqual([OLD_RELEASE, OLD_CONTRACT]);
    expect(current.contract).toBe(NEW_CONTRACT);
    expect(current.contract).not.toBe(old.contract);
  });

  test('each dashboard on its own server shows no version notice', async ({ page }) => {
    for (const release of [old, current]) {
      await seedConnection(page, release.server);
      await open(page, release, 'tab=home');
      await expect(page.getByText('total runs')).toBeVisible();
      await page.keyboard.press('?');
      const about = page.getByTestId('about-versions');
      // Fails for a bundle that was not rebuilt from this checkout.
      await expect(about).toContainText(`API contract ${release.contract} ·`);
      await expect(about).toContainText('compatible');
      await expect(page.getByTestId('version-notice')).toHaveCount(0);
    }
  });

  for (const pair of mixed) {
    test.describe(pair.title, () => {
      test('says what differs and what to do', async ({ page }) => {
        const [ui, api] = [pair.ui(), pair.api()];
        await useDashboardOf(page, () => ui, api);
        await open(page, api, 'tab=home');
        const notice = page.getByTestId('version-notice');
        await expect(notice).toContainText(`the server (novafabric ${api.version}, API contract ${api.contract})`);
        await expect(notice).toContainText('What to do:');
        if (ui === current) {
          await expect(notice).toContainText('is older than this dashboard');
          // The old server has these routes and no name for them: it must not be said to lack them.
          await expect(notice).toContainText('too old to report whether it serves:');
          await expect(notice).not.toContainText('does not serve');
        }
        await page.keyboard.press('?');
        // The page really is the other release's.
        await expect(page.getByTestId('about-versions')).toContainText(`API contract ${ui.contract} ·`);
      });

      test('counts the runs of the server it talks to', async ({ page }) => {
        const api = pair.api();
        await useDashboardOf(page, pair.ui, api);
        await open(page, api, 'tab=home');
        const card = page.getByRole('button', { name: /Debug & Investigate/ });
        // The number and its label are siblings: the label's parent holds both.
        const stat = (label: string) => card.getByText(label, { exact: true }).locator('..');
        await expect(stat('total runs')).toHaveText(`${api.runs}total runs`);
        await expect(stat('failed')).toHaveText(`${api.failed}failed`);
        await expect(stat('recorded success')).toHaveText(`${api.runs - api.failed}recorded success`);
        await open(page, api, 'tab=runs');
        await expect(page.locator('[class*="group/run"]')).toHaveCount(api.runs);
      });

      test('saves a view on the server it talks to', async ({ page }) => {
        const api = pair.api();
        await useDashboardOf(page, pair.ui, api);
        // This dashboard keeps the saved views behind "More filters"; the old one does not.
        const showSaved = async () => {
          if (pair.ui() !== current) return;
          const more = page.getByRole('button', { name: 'More filters' });
          await expect(more).toBeVisible();
          // It stays open across a reload, where a second click would close it.
          if (await more.getAttribute('aria-expanded') !== 'true') await more.click();
        };
        await open(page, api, 'tab=runs');
        await showSaved();
        await page.getByPlaceholder(/save current as/i).fill('mixed-version-view');
        await page.getByRole('button', { name: 'Save', exact: true }).click();
        await expect(page.getByRole('button', { name: /mixed-version-view/ }).first()).toBeVisible();
        await page.reload();
        await showSaved();
        await expect(page.getByRole('button', { name: /mixed-version-view/ }).first()).toBeVisible();
      });

      test('every view and link works as on its own server', async ({ browser }) => {
        test.setTimeout(1_200_000);
        const [ui, api] = [pair.ui(), pair.api()];
        const run = async (server: Release) => {
          const context = await browser.newContext();
          try {
            return await walk(await context.newPage(), ui, server);
          } finally {
            await context.close();
          }
        };
        const own = await run(ui);
        const both = await run(api);
        expect([...both].filter((s) => !own.has(s)), 'only with the other release\'s server').toEqual([]);
        // Wrong on any server: these are never taken as the dashboard's own behaviour.
        expect([...both].filter((s) => /: (?:crashed|empty|script error)/.test(s))).toEqual([]);
      });
    });
  }

  test('a page left open while the server changes says to reload, and works after it', async ({ page }) => {
    let ui = current;
    await useDashboardOf(page, () => ui, old);
    await open(page, old, 'tab=home');
    await expect(page.getByText('total runs')).toBeVisible();
    ui = old; // the server now holds the files of another build
    await page.keyboard.press('g');
    await page.keyboard.press('d'); // the Diff view, not loaded yet
    await expect(page.getByText('A file of this dashboard could not be loaded.')).toBeVisible();
    await page.getByRole('button', { name: 'Reload page' }).click();
    await expect(page.getByText('A file of this dashboard could not be loaded.')).toHaveCount(0);
    await expect(page.getByLabel('Filter recent runs')).toBeVisible();
  });
});
