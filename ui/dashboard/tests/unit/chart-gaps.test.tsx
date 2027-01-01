/**
 * A chart draws what was measured. A missing value breaks a line instead of
 * being bridged, and a day without runs keeps its place on the axis.
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const day = (bucket: string, p50: number | null) => ({
  bucket, run_count: 2, failed_count: 0, model_call_count: 0, tool_call_count: 0,
  duration_samples: p50 === null ? 0 : 2, duration_ms_p50: p50, duration_ms_p95: p50, duration_ms_max: p50,
});

vi.mock('@/lib/api', async (original) => ({
  ...(await original<typeof import('@/lib/api')>()),
  api: {
    analyticsSummary: async () => ({
      // Nothing ran on 2 and 3 December.
      buckets: [day('2026-12-01', 100), day('2026-12-04', 200), day('2026-12-05', 300)],
      totals: { run_count: 6, failed_count: 0, model_call_count: 0, tool_call_count: 0 },
      since: null, until: null, aggregate: { computable: true },
    }),
  },
  getConnection: () => ({ token: 'tok', base: 'http://nova.test' }),
}));

import ReportChart, { type ReportChartSpec } from '@/components/dashboard/ReportChart';
import AnalyticsTab from '@/components/dashboard/tabs/AnalyticsTab';
import AggregateStrip from '@/components/dashboard/tabs/runs/AggregateStrip';
import { splitAtGaps } from '@/lib/chartFormat';

afterEach(cleanup);

describe('splitAtGaps', () => {
  it('starts a new run after a missing value', () => {
    expect(splitAtGaps([1, 2, null, 4, undefined, 6, 7]).map((run) => run.map((p) => p.i)))
      .toEqual([[0, 1], [3], [5, 6]]);
  });
});

describe('a report line chart', () => {
  const spec: ReportChartSpec = {
    kind: 'line', x: 'run_at', y: ['score'], colors: ['#111'], title: 'Score', requires_filters: [],
  };

  it('does not join across a missing score, and shows a lone one', () => {
    const rows = [1, 2, null, 4].map((score, i) => ({ run_at: `2026-12-0${i + 1}`, score }));
    const { container } = render(<ReportChart spec={spec} rows={rows} filters={{}} />);
    const lines = container.querySelectorAll('polyline');
    expect(lines).toHaveLength(1);
    expect(lines[0].getAttribute('points')!.split(' ')).toHaveLength(2);
    const points = container.querySelectorAll('[data-series-point]');
    expect(points).toHaveLength(1);
    expect(points[0].querySelector('title')?.textContent).toBe('2026-12-04 · score: 4');
  });
});

describe('the Analytics charts', () => {
  it('keeps the days without runs and breaks the duration line there', async () => {
    render(<AnalyticsTab />);
    const durations = await screen.findByRole('img', { name: 'Run duration percentiles per day' });
    // 1 December stands alone; 4 and 5 December are one segment.
    expect(screen.getAllByTestId('duration-single-point')).toHaveLength(1);
    for (const path of durations.querySelectorAll('path[fill="none"]')) {
      expect(path.getAttribute('d')!.match(/M/g)).toHaveLength(2);
      expect(path.getAttribute('d')!.match(/L/g)).toHaveLength(1);
    }
    // Five days, so five places on the axis: one hit area each.
    const volume = screen.getByRole('img', { name: 'Runs per day' });
    expect(volume.querySelectorAll('rect[fill="transparent"]')).toHaveLength(5);
  });
});

describe('the Runs day strip', () => {
  it('keeps the days without runs and draws nothing for a count of zero', async () => {
    render(<AggregateStrip since="" until="" filterText="" statusFilter="all" search="" refreshTick={0} />);
    fireEvent.click(await screen.findByRole('button', { name: 'failed' }));
    const bars = (await screen.findByRole('img', { name: 'failed per day' })).querySelectorAll('span');
    expect(bars).toHaveLength(5);
    for (const bar of bars) expect(bar.style.height).toBe('0px');
  });
});
