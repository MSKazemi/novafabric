#!/usr/bin/env node
// Production bundle-size budget for the embedded dashboard (issue #261).
//
// Measures the files `nova serve` serves for /dashboard/ — the dashboard shell
// plus every _astro/ file it reaches (the same closure copy-dashboard.mjs puts
// in the wheel) — and fails when either budgeted number grows past
// bundle-budget.json:
//
//   totalGzipBytes         every file in the closure, gzip level 9, summed
//                          (JS, CSS, fonts, the shell HTML; lazy tab chunks included)
//   largestChunkGzipBytes  the largest single JavaScript chunk, gzip level 9
//
// Byte counts of a build, not wall-clock timings: the same build gives the same
// numbers on any runner. Gzip output can differ by a few bytes between zlib
// versions; the budgets carry a margin well above that.
//
// Usage:
//   node scripts/check-bundle-budget.mjs              # measures dist/ (after `npm run build`)
//   node scripts/check-bundle-budget.mjs <root>       # any tree with <root>/dashboard/index.html
//                                                     # and <root>/_astro/, e.g. src/novafabric/serve/static
//
// Exit codes: 0 within budget, 1 over budget, 2 no build to measure / bad budget file.

import { existsSync, readFileSync, statSync } from 'node:fs';
import { gzipSync } from 'node:zlib';
import { basename, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { assetClosure, missingShellRefs } from './dashboard-assets.mjs';

const HERE = resolve(fileURLToPath(new URL('.', import.meta.url)));
const ROOT = resolve(HERE, '..');
const SHELL = resolve(ROOT, 'serve-shell');
const BUDGET_FILE = resolve(ROOT, 'bundle-budget.json');

const target = resolve(process.argv[2] ?? resolve(ROOT, 'dist'));
const shellHtml = resolve(target, 'dashboard', 'index.html');
const astroDir = resolve(target, '_astro');

const die = (msg) => {
  console.error(`[bundle-budget] ${msg}`);
  process.exit(2);
};

if (!existsSync(shellHtml)) die(`${shellHtml} not found — run 'npm run build' first, or pass a built tree.`);

let budget;
try {
  budget = JSON.parse(readFileSync(BUDGET_FILE, 'utf8')).budget;
} catch (e) {
  die(`cannot read ${BUDGET_FILE}: ${e instanceof Error ? e.message : String(e)}`);
}
for (const k of ['totalGzipBytes', 'largestChunkGzipBytes']) {
  if (!Number.isInteger(budget?.[k]) || budget[k] <= 0) die(`${BUDGET_FILE}: budget.${k} must be a positive integer`);
}

const seeds = [shellHtml, resolve(SHELL, 'index.html'), resolve(SHELL, '404.html')].filter((f) => existsSync(f));
const needed = assetClosure(astroDir, seeds);
const missing = missingShellRefs(shellHtml, needed);
if (missing.length > 0) die(`the dashboard shell references assets that are not in ${astroDir}: ${missing.join(', ')}`);

const gz = (buf) => gzipSync(buf, { level: 9 }).length;
const files = [shellHtml, ...[...needed].sort().map((n) => resolve(astroDir, n))].map((path) => {
  const buf = readFileSync(path);
  return { path, name: basename(path), raw: statSync(path).size, gzip: gz(buf) };
});

const kind = (name) => (/\.m?js$/.test(name) ? 'js' : name.endsWith('.css') ? 'css' : /\.(woff2?|ttf|otf)$/.test(name) ? 'font' : 'other');
const sum = (xs) => xs.reduce((a, f) => a + f.gzip, 0);
const js = files.filter((f) => kind(f.name) === 'js').sort((a, b) => b.gzip - a.gzip);

const measured = {
  totalGzipBytes: sum(files),
  largestChunkGzipBytes: js[0]?.gzip ?? 0,
};

const kib = (n) => `${(n / 1024).toFixed(1)} KiB`;
console.log(`[bundle-budget] measured ${relative(process.cwd(), target) || '.'}: ${files.length} files (shell + ${needed.size} _astro)`);
for (const k of ['js', 'css', 'font', 'other']) {
  const group = files.filter((f) => kind(f.name) === k);
  if (group.length > 0) console.log(`  ${k.padEnd(5)} ${String(group.length).padStart(3)} files  ${kib(sum(group)).padStart(10)} gzip`);
}
console.log('  largest JS chunks (gzip):');
for (const f of js.slice(0, 5)) console.log(`    ${kib(f.gzip).padStart(10)}  ${f.name}`);

let over = false;
for (const [k, label] of [['totalGzipBytes', 'total (gzip)'], ['largestChunkGzipBytes', 'largest JS chunk (gzip)']]) {
  const ok = measured[k] <= budget[k];
  over ||= !ok;
  const pct = ((measured[k] / budget[k]) * 100).toFixed(1);
  console.log(`  ${ok ? 'ok  ' : 'OVER'} ${label.padEnd(24)} ${String(measured[k]).padStart(9)} / ${budget[k]} bytes (${pct}% of budget)`);
}

if (over) {
  console.error(
    '[bundle-budget] over budget. Find what grew (the largest chunks are listed above) and make it smaller, '
    + 'or, if the growth is intended, raise the number in ui/dashboard/bundle-budget.json in the same PR and say why.',
  );
  process.exit(1);
}
console.log('[bundle-budget] within budget');
