/**
 * Evidence for a review of the dashboard, from a real `nova serve` in one run:
 *
 *   npm run test:audit         (playwright.audit.config.ts; no CI job runs it)
 *
 * It opens every sidebar view, the connect screen, a run, its trace, a diff and the topology
 * viewer at four widths in the dark and the light theme. For each it keeps a picture, what
 * axe finds, and the errors and requests of the page. It then compares what the dashboard
 * shows with what the API and the CLI say about the same store. `audit-index.ts` writes the
 * index when everything, dashboard-perf.spec.ts included, is over.
 *
 * It records and does not judge: a finding is a line in the index. The run fails only when
 * something could not be recorded, and that is in the index too.
 *
 * The store is made up and temporary. A page that shows the session token, a part of it, or
 * a link with a token or ticket is not photographed, and no Playwright trace is kept: a trace
 * holds the token. Keyboard use is not checked here (tests/e2e/keyboard-journeys.spec.ts).
 */
import { spawnSync } from 'node:child_process';
import { appendFileSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import AxeBuilder from '@axe-core/playwright';
import { test, expect, type Browser, type Page, type TestInfo } from '@playwright/test';
import { credentialIn, SIZES, tabsOf, THEMES, type Line, type Theme, type ViewRecord } from './audit-report';
import { pythonBin, seedConnection, skipReason, startServer, type LiveServer } from './serve-fixture';

const DASHBOARD = resolve(fileURLToPath(new URL('.', import.meta.url)), '../..');
const REPO = resolve(DASHBOARD, '../..');
const TABS = tabsOf(readFileSync(join(DASHBOARD, 'src/components/dashboard/Sidebar.tsx'), 'utf8'));
const RUN = 'perf-large-a';
const OTHER_RUN = 'perf-large-b';
const INCIDENT = 'Synthetic audit incident';
const ASSET = 'kube-rca-agent';
const VIEW_TIMEOUT = 30_000;
/** No request for this long: the view has what it asked for. */
const QUIET_MS = 800;
/** A window taller than this is cut; the longest lists are paged long before it. */
const MAX_HEIGHT = 6_000;

interface View {
  name: string;
  path: string;
  /** Only this view shows it. */
  ready: { css: string; text?: string };
  /** Open it as a browser that never connected. */
  anonymous?: boolean;
}

const VIEWS: View[] = [
  { name: 'connect', path: '/dashboard', ready: { css: 'h1', text: 'Connect to' }, anonymous: true },
  ...TABS.map(({ id, label }) => ({ name: id, path: `/dashboard?tab=${id}`, ready: { css: '#main-content h1', text: label } })),
  { name: 'run', path: `/dashboard?tab=runs&run=${RUN}`, ready: { css: 'header code', text: RUN } },
  { name: 'run-trace', path: `/dashboard?tab=runs&run=${RUN}&view=trace`, ready: { css: '[id^="trace-row-"]' } },
  { name: 'diff-result', path: `/dashboard?tab=diff&run_a=${RUN}&run_b=${OTHER_RUN}`, ready: { css: '[data-testid="aligned-diff"]' } },
  { name: 'topology', path: '/topology/', ready: { css: '[aria-label="Agent topology graph"] canvas' } },
];

test.use({
  // Headless Chromium has no GPU: SwiftShader gives the topology viewer a WebGL context.
  launchOptions: { args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] },
});
test.describe.configure({ mode: 'default' });

// In a file, not in memory: Playwright starts a new worker after a failed test.
const write = (info: TestInfo, line: Line) => {
  mkdirSync(info.project.outputDir, { recursive: true });
  const text = JSON.stringify(line);
  const credential = credentialIn(text, server?.token ?? '');
  const kept = credential ? JSON.stringify({ failure: { where: Object.keys(line)[0], error: `a record was withheld: it held ${credential}` } }) : text;
  appendFileSync(join(info.project.outputDir, 'audit.jsonl'), `${kept}\n`);
};
const failed = (info: TestInfo, where: string, e: unknown) =>
  write(info, { failure: { where, error: String(e).split('\n').slice(0, 3).join(' ').slice(0, 400) } });

let server: LiveServer;

/** The CLI on the server's store. */
function nova(...args: string[]): string {
  const done = spawnSync(pythonBin(), ['-m', 'novafabric.cli.main', ...args], {
    env: { ...server.env, NO_COLOR: '1', COLUMNS: '240' }, encoding: 'utf8', timeout: 180_000,
  });
  if (done.status !== 0) throw new Error(`nova ${args[0]} exited ${done.status}: ${done.stdout}${done.stderr}`);
  return done.stdout;
}

async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const answer = await fetch(`${server.base}${path}`, {
    // A kept connection is closed by the server while `nova()` blocks this process.
    ...init, headers: { Authorization: `Bearer ${server.token}`, 'Content-Type': 'application/json', Connection: 'close' },
  });
  if (!answer.ok) throw new Error(`${path}: HTTP ${answer.status}`);
  return (await answer.json()) as T;
}
interface RunPage { items: Array<{ run_id: string }>; total_approx: number }

test.beforeAll(async ({ browser }, info) => {
  test.setTimeout(20 * 60_000);
  // Asked for by name, so a missing browser or server is an error here and never a skip.
  const reason = skipReason();
  if (reason !== null) throw new Error(`the dashboard cannot be audited here: ${reason}`);
  if (TABS.length === 0) throw new Error('no tab found in Sidebar.tsx');
  server = await startServer(3, {
    failing: 1, seal: true, alerts: true, serveArgs: ['--topology'],
    logFile: join(info.project.outputDir, 'nova-serve.log'),
    prepare: ({ python, home, env }) => {
      const seed = spawnSync(python, [join(REPO, 'scripts/seed_dashboard_perf_store.py'), '--home', home, '--events', '200', '--lineage-nodes', '200'],
        { env, encoding: 'utf8', timeout: 5 * 60_000 });
      if (seed.status !== 0) throw new Error(`seeding failed: ${seed.stdout}\n${seed.stderr}`);
    },
  });
  nova('register', join(REPO, 'tests/fixtures/valid_agent.yaml'));
  nova('incident', 'open', '--title', INCIDENT, '--classification', 'privacy', '--severity', 'high', '--occurred-at', '2026-01-05T08:00:00+00:00');
  const [run] = (await api<RunPage>('/api/runs/search?limit=1&status=failure')).items;
  await api(`/api/evidence/${run.run_id}`, { method: 'POST', body: JSON.stringify({ confirmed: true }) });
  await api('/api/topology/seed', { method: 'POST' });
  const { version } = await api<{ version: string }>('/api/version');
  write(info, { fact: { Browser: `Chromium ${browser.version()}, headless, software WebGL`, Server: `nova serve ${version}` } });
  // Not with the token: the document is public on a loopback server.
  const doc = await (await fetch(`${server.base}/api/openapi.json`, { headers: { Connection: 'close' } })).text();
  writeFileSync(join(info.project.outputDir, 'openapi.json'), doc);
});
test.afterAll(async () => { await server?.stop(); });

// ── One view ──────────────────────────────────────────────────────────────

/** Ids differ per run of this script; without them one error is one line. */
const withoutIds = (s: string) => s.replaceAll(server.base, '')
  .replace(/\b[0-9A-HJKMNP-TV-Z]{26}\b/g, '{id}').replace(/\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b/g, '{id}');

/** Collect the page's errors and requests; `quiet` waits until it has stopped asking. */
function watch(page: Page) {
  const open = new Set<unknown>();
  const problems = new Set<string>();
  const requests = new Set<string>();
  let last = Date.now();
  const problem = (text: string) => {
    problems.add(credentialIn(text, server.token) ? 'an error text with a credential in it (withheld)' : withoutIds(text).slice(0, 300));
  };
  page.on('request', (r) => {
    const url = new URL(r.url());
    if (url.origin !== server.base) {
      if (/^https?:/.test(r.url())) problem(`request to another origin: ${url.origin}`);
      return;
    }
    last = Date.now();
    open.add(r);
    if (/^\/(api|topology)\//.test(url.pathname) && ['fetch', 'xhr', 'eventsource'].includes(r.resourceType())) {
      requests.add(`${r.method()} ${url.pathname}`);
    }
  });
  const done = (r: unknown) => { if (open.delete(r)) last = Date.now(); };
  page.on('requestfinished', done);
  page.on('requestfailed', done);
  page.on('response', (r) => {
    // A stream stays open; it is not something the view waits for.
    if ((r.headers()['content-type'] ?? '').startsWith('text/event-stream')) done(r.request());
    if (r.status() >= 400) problem(`HTTP ${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`);
  });
  page.on('console', (m) => {
    // Said again, with the path, by the line above.
    if (m.type() === 'error' && !m.text().startsWith('Failed to load resource')) problem(`console: ${m.text()}`);
  });
  page.on('pageerror', (e) => problem(`uncaught: ${e.message}`));
  return {
    problems, requests,
    quiet: async () => {
      const until = Date.now() + VIEW_TIMEOUT;
      while (open.size > 0 || Date.now() - last < QUIET_MS) {
        if (Date.now() > until) { problem(`still loading after ${VIEW_TIMEOUT / 1000} s`); return; }
        await page.waitForTimeout(100);
      }
    },
  };
}

/** Everything a picture of the page could show as text. */
const visibleText = (page: Page) => page.evaluate(() => [
  document.body.innerText,
  ...Array.from(document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>('input, textarea'))
    .filter((el) => el.type !== 'password').flatMap((el) => [el.value, el.placeholder]),
].join('\n'));

async function picture(page: Page, file: string): Promise<void> {
  const credential = credentialIn(await visibleText(page), server.token);
  if (credential) throw new Error(`no picture: the page shows ${credential}`);
  await page.screenshot({ path: file, animations: 'disabled', caret: 'hide' });
}

async function openView(page: Page, view: View): Promise<void> {
  if (!view.anonymous) await seedConnection(page, server);
  await page.goto(`${server.base}${view.path}`);
  await expect(page.locator(view.ready.css).filter({ hasText: view.ready.text ?? '' }).first()).toBeVisible({ timeout: VIEW_TIMEOUT });
}

async function record(info: TestInfo, browser: Browser, view: View, size: (typeof SIZES)[number], theme: Theme): Promise<void> {
  const context = await browser.newContext({ viewport: { ...size }, colorScheme: theme, reducedMotion: 'reduce' });
  try {
    await context.addInitScript((t) => {
      try { localStorage.setItem('novafabric.theme', t); } catch { /* a frame without storage */ }
    }, theme);
    const page = await context.newPage();
    const seen = watch(page);
    await openView(page, view);
    await seen.quiet();
    await page.evaluate(() => document.fonts.ready);
    if (await page.getByText(/view hit an error/).count() > 0) throw new Error('the view shows its error screen');

    const folder = join(info.project.outputDir, 'pictures');
    mkdirSync(folder, { recursive: true });
    const name = `${view.name}-${size.width}-${theme}`;
    const pictures = [`${name}.png`];
    await picture(page, join(folder, pictures[0]));

    const axe = await new AxeBuilder({ page }).analyze();
    const layout = await page.evaluate(() => {
      const root = document.documentElement;
      const hidden = Array.from(document.querySelectorAll('body, body *'))
        .filter((el) => ['auto', 'scroll'].includes(getComputedStyle(el).overflowY) || el === document.body)
        .map((el) => el.scrollHeight - el.clientHeight);
      return { sideways: Math.max(0, root.scrollWidth - root.clientWidth), below: Math.max(0, ...hidden) };
    });
    if (layout.below > 8) {
      await page.setViewportSize({ width: size.width, height: Math.min(MAX_HEIGHT, size.height + layout.below) });
      await seen.quiet();
      pictures.push(`${name}-all.png`);
      await picture(page, join(folder, pictures[1]));
    }
    const line: ViewRecord = {
      view: view.name, width: size.width, theme,
      pictures: pictures.map((p) => `pictures/${p}`),
      axe: axe.violations.map((v) => ({
        rule: v.id, impact: v.impact ?? 'unknown', help: v.help, nodes: v.nodes.length, example: String(v.nodes[0]?.target ?? '').slice(0, 160),
      })),
      axeIncomplete: axe.incomplete.map((v) => v.id),
      sidewaysPx: layout.sideways,
      problems: [...seen.problems],
      requests: [...seen.requests],
    };
    write(info, { view: line });
  } finally {
    await context.close();
  }
}

for (const size of SIZES) {
  for (const theme of THEMES) {
    test(`every view at ${size.width} px, ${theme}`, async ({ browser }, info) => {
      test.setTimeout(VIEWS.length * 90_000);
      for (const view of VIEWS) {
        await record(info, browser, view, size, theme).catch((e) => failed(info, `${view.name} ${size.width} ${theme}`, e));
      }
    });
  }
}

// ── The same store, asked three ways ──────────────────────────────────────

test('the dashboard, the API and the CLI agree on one store', async ({ browser }, info) => {
  test.setTimeout(15 * 60_000);
  const compare = async (check: string, sides: Record<string, () => Promise<unknown> | unknown>) => {
    try {
      const said: Record<string, string> = {};
      for (const [side, ask] of Object.entries(sides)) said[side] = String(await ask());
      write(info, { parity: { check, said, same: new Set(Object.values(said)).size === 1 } });
    } catch (e) {
      failed(info, `parity: ${check}`, e);
    }
  };
  const context = await browser.newContext({ viewport: { ...SIZES[0] } });
  const page = await context.newPage();
  const tab = async (id: string) => {
    await openView(page, VIEWS.find((v) => v.name === id)!);
    return page.locator('#main-content');
  };
  /** `Runs (22)` or `Runs (22 of ~40)`: the total is the last number. */
  const runsShown = async (wanted: number) => {
    const heading = page.locator('h3', { hasText: /^\s*Runs/ }).first();
    await expect(heading).toHaveText(new RegExp(`\\D${wanted}\\)$`)).catch(() => { /* what it does say is the answer */ });
    return /(\d+)\)\s*$/.exec((await heading.textContent()) ?? '')?.[1] ?? 'no number';
  };
  const counted = (args: string[]) => {
    const { rows } = JSON.parse(nova('query', '--select', 'count() AS n', '--json', ...args)) as { rows: Array<Record<string, unknown>> };
    return rows[0]?.n ?? 0;
  };
  try {
    const total = (await api<RunPage>('/api/runs/search?limit=1')).total_approx;
    await compare('number of runs', {
      dashboard: async () => { await tab('runs'); return runsShown(total); },
      API: () => total,
      'nova query': () => counted([]),
    });
    const failures = (await api<RunPage>('/api/runs/search?limit=1&status=failure')).total_approx;
    await compare('number of failed runs', {
      dashboard: async () => {
        await (await tab('runs')).getByRole('group', { name: 'Run status' }).getByRole('button', { name: 'failure', exact: true }).click();
        return runsShown(failures);
      },
      API: () => failures,
      'nova query': () => counted(['--where', 'status = failure']),
    });
    const shows = async (id: string, text: string) => {
      const found = (await tab(id)).getByText(text).first();
      return found.waitFor({ timeout: VIEW_TIMEOUT }).then(() => 'listed', () => 'not listed');
    };
    await compare(`registered asset ${ASSET}`, {
      dashboard: () => shows('registry', ASSET),
      API: async () => (JSON.stringify(await api('/api/assets')).includes(`"${ASSET}"`) ? 'listed' : 'not listed'),
      'nova list': () => (nova('list').includes(ASSET) ? 'listed' : 'not listed'),
    });
    await compare('open incident', {
      dashboard: () => shows('incidents', INCIDENT),
      API: async () => (JSON.stringify(await api('/api/incidents')).includes(INCIDENT) ? 'listed' : 'not listed'),
      'nova incident list': () => (nova('incident', 'list').includes(INCIDENT) ? 'listed' : 'not listed'),
    });
    try {
      const listed = Object.keys(JSON.parse(readFileSync(join(DASHBOARD, 'src/components/dashboard/commands/commandParity.json'), 'utf8')) as object);
      const done = spawnSync(pythonBin(), ['-c', 'from novafabric.cli.introspect import command_paths; print("\\n".join(command_paths()))'],
        { env: server.env, encoding: 'utf8', timeout: 180_000 });
      if (done.status !== 0) throw new Error(done.stderr);
      const real = done.stdout.trim().split('\n');
      const only = (a: string[], b: string[]) => a.filter((c) => !b.includes(c)).sort().join(', ') || 'none';
      const said = {
        'dashboard\'s list': `${listed.length} commands, not in the CLI: ${only(listed, real)}`,
        CLI: `${real.length} commands, not in the dashboard's list: ${only(real, listed)}`,
      };
      write(info, { parity: { check: 'CLI commands', said, same: only(listed, real) === 'none' && only(real, listed) === 'none' } });
    } catch (e) {
      failed(info, 'parity: CLI commands', e);
    }
  } finally {
    await context.close();
  }
});

test('everything could be recorded', async ({}, info) => {
  const raw = readFileSync(join(info.project.outputDir, 'audit.jsonl'), 'utf8');
  const lines = raw.split('\n').filter(Boolean).map((l) => JSON.parse(l) as Line);
  expect(lines.flatMap((l) => ('failure' in l ? [l.failure] : []))).toEqual([]);
});
