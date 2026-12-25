import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { summarize } from '../live/perf-report';

/** What CI appends to the job summary: scripts/browser-budget-summary.mjs on a results folder. */
let results: string;
beforeEach(() => { results = mkdtempSync(join(tmpdir(), 'budget-summary-')); });
afterEach(() => rmSync(results, { recursive: true, force: true }));

let minute = 0;
function times(folder: string, openRun: number[], cpu = 'Test CPU', commit = 'abc123'): void {
  mkdirSync(join(results, folder));
  writeFileSync(join(results, folder, 'interaction-times.json'), JSON.stringify({
    measuredAt: `2026-01-01T00:${String(minute++).padStart(2, '0')}:00.000Z`,
    machine: { browser: 'Chromium 1.2.3', cpu, threads: 4, memoryGB: 16, os: 'linux 6', loadAverage: [0.5, 0.4, 0.3], commit },
    notes: ['a note'],
    notMeasured: ['a real server', 'frame rate'],
    metrics: summarize(openRun.map((value) => ({ metric: 'Open a run: until shown', unit: 'ms', worse: 'higher', value }))),
  }));
}

function summary(): string {
  const run = spawnSync(process.execPath, ['scripts/browser-budget-summary.mjs', results], { encoding: 'utf8' });
  expect(run.status, run.stderr).toBe(0);
  return run.stdout;
}

describe('browser budget job summary', () => {
  it('names the machine, the browser and what one run did not measure', () => {
    times('one', [30, 10, 20]);
    const text = summary();
    expect(text).toContain('Interaction times on mocked data (no budget)');
    expect(text).toContain('Chromium 1.2.3 · Test CPU, 4 threads, 16 GB');
    expect(text).toContain('| Open a run: until shown | ms | 3 | 20 | 30 | 30 |');
    expect(text).toMatch(/Not measured:\n\n- a real server\n- frame rate/);
    expect(text).not.toContain('Median of each run');
  });

  it('shows how far three runs are apart in one table', () => {
    times('c', [10]); // the order is that of the runs, not of the folder names
    times('a', [30]);
    times('b', [20]);
    const text = summary();
    expect(text).toContain('| Open a run: until shown | ms | 3 | 10 · 30 · 20 | 10 · 30 · 20 | 30 |');
    expect(text).toContain('each run: 0.5, 0.4, 0.3 · 0.5, 0.4, 0.3 · 0.5, 0.4, 0.3');
    expect(text.match(/Not measured:/g)).toHaveLength(1);
  });

  it('does not put runs of another machine or commit in one table', () => {
    times('a', [10]);
    times('b', [30], 'Other CPU');
    times('c', [20], 'Test CPU', 'def456');
    const text = summary();
    expect(text).not.toContain('Median of each run');
    expect(text.match(/Interaction times on mocked data/g)).toHaveLength(3);
  });

  it('says so when a report cannot be read, and when nothing was measured', () => {
    mkdirSync(join(results, 'broken'));
    writeFileSync(join(results, 'broken', 'interaction-times.json'), '{');
    const text = summary();
    expect(text).toContain('No measurements were written');
    expect(text).toMatch(/Unreadable interaction times: .*interaction-times\.json/);
  });
});
