// Print the real-browser budget measurements as a Markdown table (issue #261).
//
// tests/e2e/browser-budget.spec.ts writes one budget-measurements.json per test
// into its Playwright output directory. CI appends this table to the job summary,
// so every run shows the measured values next to the budgets, passing or not.
//
// The interaction times of the same spec (interaction-times.json) follow in a table of
// their own, with the machine and the browser that took them. They have no budget.
// Several runs (`--repeat-each=3`) share one table that shows how far they are apart.
//
// Usage: node scripts/browser-budget-summary.mjs [test-results-dir]   (default: test-results)
// Always exits 0: the spec, not this script, is the gate.

import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { spread, spreadTable, toTable } from '../tests/live/perf-report.ts';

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

/** Runs that may be compared: the same browser, machine and commit. */
const groups = new Map();
for (const file of reports(root, 'interaction-times.json')) {
  try {
    const times = JSON.parse(readFileSync(file, 'utf8'));
    const { browser, cpu, threads, memoryGB, os, commit } = times.machine;
    const key = `${browser} · ${cpu}, ${threads} threads, ${memoryGB} GB · ${os} · commit ${commit}`;
    groups.set(key, [...(groups.get(key) ?? []), times]);
  } catch (e) {
    console.log(`\nUnreadable interaction times: ${file} (${e})`);
  }
}

const list = (items) => items.map((n) => `- ${n}`).join('\n');
for (const [where, runs] of groups) {
  runs.sort((a, b) => a.measuredAt.localeCompare(b.measuredAt));
  console.log('\n### Interaction times on mocked data (no budget)\n');
  console.log(where);
  console.log(`\nLoad average (1, 5, 15 min) at the end of each run: ${runs.map((r) => r.machine.loadAverage.join(', ')).join(' · ')}\n`);
  console.log(runs.length === 1 ? toTable(runs[0].metrics, []) : spreadTable(spread(runs.map((r) => r.metrics))));
  console.log(`\n${list(runs[0].notes)}\n\nNot measured:\n\n${list(runs[0].notMeasured)}`);
}
