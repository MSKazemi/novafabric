import { describe, expect, it } from 'vitest';
import {
  frameStats, median, missingMetrics, percentile, RequestLedger, slowestInteraction, spread, spreadTable, summarize, toTable,
  type Sample,
} from '../live/perf-report';

const ms = (metric: string, value: number): Sample => ({ metric, unit: 'ms', worse: 'higher', value });

describe('dashboard performance report', () => {
  it('takes nearest-rank percentiles and the usual median', () => {
    const twenty = Array.from({ length: 20 }, (_, i) => 20 - i);
    expect(percentile(twenty, 95)).toBe(19);
    expect(percentile([7], 95)).toBe(7);
    expect(median([9, 1, 5])).toBe(5);
    expect(median([1, 2, 3, 10])).toBe(2.5);
    expect(() => percentile([], 95)).toThrow(/no samples/);
  });

  it('reports the bad end of a metric, low for a frame rate', () => {
    const fps: Sample[] = Array.from({ length: 20 }, (_, i) => ({ metric: 'fps', unit: 'fps', worse: 'lower', value: i + 41 }));
    const [clicks, frames] = summarize([ms('click', 30), ms('click', 10), ...fps]);
    expect([clicks.median, clicks.p95, clicks.worst]).toEqual([20, 30, 30]);
    expect([frames.n, frames.p95, frames.worst]).toEqual([20, 42, 41]);
  });

  it('refuses a sample that is not a number, or one metric in two units', () => {
    expect(() => summarize([ms('click', Number.NaN)])).toThrow(/not a number/);
    expect(() => summarize([ms('x', 1), { ...ms('x', 1), unit: 'bytes' }])).toThrow(/disagree/);
  });

  it('turns frame timestamps into a rate and its slow frames', () => {
    const steady = frameStats([0, 20, 40, 60, 80, 100]);
    expect(steady).toEqual({ fps: 50, p95FrameMs: 20, longestFrameMs: 20 });
    expect(frameStats([0, 20, 40, 540]).longestFrameMs).toBe(500);
    expect(() => frameStats([0, 16])).toThrow(/too few frames/);
  });

  it('takes the slowest interaction, ignores other events, and says when none was reported', () => {
    expect(slowestInteraction([{ id: 0, duration: 900 }, { id: 5, duration: 48 }, { id: 6, duration: 72 }], 16))
      .toEqual({ ms: 72, belowFloor: false });
    expect(slowestInteraction([{ id: 0, duration: 900 }], 16)).toEqual({ ms: 16, belowFloor: true });
  });

  it('lists a metric without samples as NOT_RUN and prints no verdict', () => {
    const samples = [ms('click', 30)];
    const missing = missingMetrics(['click', 'pan'], samples);
    expect(missing.map((m) => m.what)).toEqual(['pan']);
    const table = toTable(summarize(samples), missing);
    expect(table).toContain('| click | ms | 1 | 30 | 30 | 30 |');
    expect(table).toMatch(/NOT_RUN[\s\S]*- pan:/);
    expect(table).not.toMatch(/budget|within|over/i);
  });

  it('shows how far several runs are apart, without a verdict', () => {
    const run = (click: number, fps: number) => summarize([ms('click', click), { metric: 'pan', unit: 'fps', worse: 'lower', value: fps }]);
    const [click, pan] = spread([run(30, 58), run(50, 41), run(40, 60)]);
    expect(click).toEqual({ metric: 'click', unit: 'ms', worse: 'higher', medians: [30, 50, 40], p95s: [30, 50, 40], worst: 50 });
    expect(pan.worst).toBe(41);
    expect(spreadTable([click])).toContain('| click | ms | 3 | 30 · 50 · 40 | 30 · 50 · 40 | 50 |');
    // A run without the metric is not hidden: fewer entries than runs.
    expect(spread([run(30, 58), []])[0].medians).toEqual([30]);
    expect(() => spread([summarize([ms('x', 1)]), summarize([{ ...ms('x', 1), unit: 'bytes' }])])).toThrow(/disagree/);
  });

  it('counts what ended, without what the cache or a stream gave', () => {
    const page = new RequestLedger();
    for (const id of ['app', 'font', 'runs']) page.started(id, `/${id}`);
    page.redirected(100);
    page.fromCache('font');
    page.isStream('runs');
    expect([page.ended('app', 500), page.ended('font', 0), page.ended('runs', 9), page.ended('other', 9)])
      .toEqual([true, true, false, false]);
    expect([page.requests, page.bytes, page.openUrls()]).toEqual([2, 600, []]);
  });

  it('closes a worker script whose end another session was told of', () => {
    const cold = new RequestLedger();
    cold.started('1', '/page.js');
    cold.started('2', '/worker.js');
    cold.endedElsewhere('/worker.js', 700);
    expect([cold.requests, cold.bytes, cold.openUrls()]).toEqual([1, 700, ['/page.js']]);
    expect(cold.ended('2', 700)).toBe(false); // told late: not counted again

    const warm = new RequestLedger();
    warm.started('3', '/worker.js');
    warm.endedElsewhere('/worker.js', 0);
    expect([warm.requests, warm.openUrls()]).toEqual([0, []]);
  });
});
