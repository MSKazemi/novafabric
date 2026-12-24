/**
 * Writes the index of an audit run (playwright.audit.config.ts), after the last test and
 * whatever failed: a missing part is then a line of the index and not a missing index.
 */
import { spawnSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { cpus, platform, release, totalmem } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { FullConfig } from '@playwright/test';
import { credentialIn, tabsOf, toIndex, type Line, type OpenApi } from './audit-report';
import { toTable, type NotRun, type Summary } from './perf-report';

const DASHBOARD = resolve(fileURLToPath(new URL('.', import.meta.url)), '../..');

const NOT_COVERED = [
  { what: 'Browsers other than Chromium', reason: 'one browser is started' },
  { what: 'A screen reader, and a person looking at the pictures', reason: 'needs a person' },
  { what: 'Keyboard-only use', reason: 'tests/e2e/keyboard-journeys.spec.ts checks it on a mocked server' },
  { what: 'Zoom of 200 % and 400 %, forced colors', reason: 'tests/e2e/dashboard-reflow.spec.ts and dashboard-a11y.spec.ts check them on a mocked server' },
  { what: 'What opens on a click: dialogs, menus, inner tabs, forms', reason: 'only the views themselves are opened' },
  { what: 'Server mode, TLS, sign-in, roles, several tenants', reason: 'the server is a local one with one token' },
  { what: 'Real data, and stores with more than 25 runs in the pictures', reason: 'the store is made up and small' },
  { what: 'A GPU, a slow or remote network', reason: 'headless browser and loopback' },
];

function performance(folder: string | undefined): string {
  if (!folder) return 'NOT_RUN: left out with NOVA_AUDIT_PERF=0.';
  const file = join(folder, 'dashboard-perf.json');
  if (!existsSync(file)) return 'NOT_RUN: the measurement wrote no report.';
  const report = JSON.parse(readFileSync(file, 'utf8')) as {
    fixture: unknown; notes: string[]; metrics: Summary[]; notRun: NotRun[]; failures: unknown[];
  };
  return [
    `Times of one machine, without a pass mark. Sizes: ${JSON.stringify(report.fixture)}. Every sample: \`perf/dashboard-perf.json\`.`,
    '', toTable(report.metrics, report.notRun), '',
    `Failed attempts: ${report.failures.length}. ${report.notes.join('. ')}.`,
  ].join('\n');
}

/** Delete every text file with a link that carries a credential; nobody should have to notice it later. */
function withhold(root: string): string[] {
  const texts = readdirSync(root, { recursive: true, encoding: 'utf8' }).filter((f) => /\.(md|json|jsonl|log|txt)$/.test(f));
  return texts.filter((f) => {
    if (!credentialIn(readFileSync(join(root, f), 'utf8'), '')) return false;
    rmSync(join(root, f));
    return true;
  });
}

export default function writeIndex(config: FullConfig): void {
  const folder = (name: string) => config.projects.find((p) => p.name === name)?.outputDir;
  const views = folder('audit');
  if (!views) return;
  const root = dirname(views);
  const git = (...args: string[]) => spawnSync('git', ['-C', DASHBOARD, ...args], { encoding: 'utf8' }).stdout.trim();
  const raw = join(views, 'audit.jsonl');
  const lines = existsSync(raw) ? readFileSync(raw, 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l) as Line) : [];
  const spec = join(views, 'openapi.json');
  const withheld = existsSync(root) ? withhold(root) : [];
  const tabs = tabsOf(readFileSync(join(DASHBOARD, 'src/components/dashboard/Sidebar.tsx'), 'utf8')).map((t) => t.id);
  const index = toIndex({
    commit: git('rev-parse', 'HEAD'),
    changed: git('status', '--porcelain', '--untracked-files=no').split('\n').filter(Boolean).map((l) => l.trim().split(/\s+/).pop()!),
    date: new Date().toISOString(),
    facts: {
      Machine: `${cpus()[0]?.model.trim()}, ${cpus().length} threads, ${Math.round(totalmem() / 1e9)} GB, ${platform()} ${release()}, Node ${process.version}`,
      ...Object.assign({}, ...lines.flatMap((l) => ('fact' in l ? [l.fact] : []))),
    },
    views: ['connect', ...tabs, 'run', 'run-trace', 'diff-result', 'topology'],
    records: lines.flatMap((l) => ('view' in l ? [{ ...l.view, pictures: l.view.pictures.map((p) => `views/${p}`) }] : [])),
    parity: lines.flatMap((l) => ('parity' in l ? [l.parity] : [])),
    failures: [
      ...lines.flatMap((l) => ('failure' in l ? [l.failure] : [])),
      ...withheld.map((f) => ({ where: f, error: 'deleted: it held a link with a token or ticket' })),
    ],
    notCovered: NOT_COVERED,
    openApi: existsSync(spec) ? (JSON.parse(readFileSync(spec, 'utf8')) as OpenApi) : null,
    performance: performance(folder('perf')),
  });
  writeFileSync(join(root, 'index.md'), index);
  console.log(`\nIndex: ${join(root, 'index.md')}`);
  if (withheld.length > 0) throw new Error(`deleted, because a credential was in it: ${withheld.join(', ')}`);
}
