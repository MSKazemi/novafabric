// Print the real-browser budget measurements as a Markdown table (issue #261).
//
// tests/e2e/browser-budget.spec.ts writes one budget-measurements.json per test
// into its Playwright output directory. CI appends this table to the job summary,
// so every run shows the measured values next to the budgets, passing or not.
//
// The interaction times of the same spec (interaction-times.json) follow in a table of
// their own, with the machine and the browser that took them. They have no budget.
//
// Usage: node scripts/browser-budget-summary.mjs [test-results-dir]   (default: test-results)
// Always exits 0: the spec, not this script, is the gate.

import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';

const root = resolve(process.argv[2] ?? 'test-results');

function* reports(dir, file) {
  if (!existsSync(dir)) return;
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) yield* reports(p, file);
    else if (name === file) yield p;
  }
}

const rows = [];
for (const file of reports(root, 'budget-measurements.json')) {
  try {
    const { test, measurements } = JSON.parse(readFileSync(file, 'utf8'));
    for (const m of measurements ?? []) rows.push({ test, ...m });
  } catch (e) {
    rows.push({ test: file, metric: 'unreadable report', value: NaN, budget: NaN, unit: String(e) });
  }
}

const fmt = (n) => (Number.isFinite(n) ? n.toLocaleString('en-US') : 'n/a');
console.log('### Dashboard real-browser budgets (issue #261)\n');
if (rows.length === 0) {
  console.log('No measurements were written: the budget tests did not reach their checks (see the test log).');
} else {
  console.log('| Metric | Measured | Budget | Unit | Within | Test |');
  console.log('|---|---:|---:|---|---|---|');
  rows.sort((a, b) => a.metric.localeCompare(b.metric));
  for (const r of rows) {
    const ok = Number.isFinite(r.value) && r.value <= r.budget ? 'yes' : '**no**';
    console.log(`| \`${r.metric}\` | ${fmt(r.value)} | ${fmt(r.budget)} | ${r.unit} | ${ok} | ${r.test} |`);
  }
  console.log('\nBudgets: `ui/dashboard/browser-budget.json`.');
}

for (const file of reports(root, 'interaction-times.json')) {
  let times;
  try {
    times = JSON.parse(readFileSync(file, 'utf8'));
  } catch (e) {
    console.log(`\nUnreadable interaction times: ${file} (${e})`);
    continue;
  }
  const { machine } = times;
  console.log('\n### Interaction times on mocked data (no budget)\n');
  console.log(`${machine.browser} · ${machine.cpu}, ${machine.threads} threads, ${machine.memoryGB} GB · ${machine.os} · load ${machine.loadAverage.join(', ')} · commit ${machine.commit}\n`);
  console.log('| Interaction | Unit | n | Median | p95 | Worst |');
  console.log('|---|---|---:|---:|---:|---:|');
  for (const m of times.metrics) {
    console.log(`| ${m.metric} | ${m.unit} | ${m.n} | ${fmt(m.median)} | ${fmt(m.p95)} | ${fmt(m.worst)} |`);
  }
  console.log(`\n${times.notes.map((n) => `- ${n}`).join('\n')}\n\nNot measured:\n\n${times.notMeasured.map((n) => `- ${n}`).join('\n')}`);
}
