import { describe, expect, it } from 'vitest';
import {
  frameStats, median, missingMetrics, percentile, slowestInteraction, summarize, toTable, type Sample,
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
});
