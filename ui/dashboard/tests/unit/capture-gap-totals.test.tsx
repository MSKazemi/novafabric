/**
 * A total of calls over runs that could not record them all is not the whole.
 * Where the server counts such runs, Analytics, Home and Cost say so.
 */
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const gaps = vi.hoisted(() => ({ value: {} as Record<string, number> }));
const report = () => ({
  ok: true, backend: 'capsules', run_id: null, days: 7, note: '',
  totals: { input_tokens: 10, completion_tokens: 5, cost_usd: 0.5 },
  by_model: [{ model_id: 'm', calls: 3, cost_usd: 0.5 }],
  aggregate: { computable: true },
  ...gaps.value,
});

vi.mock('@/lib/api', async (original) => ({
  ...(await original<typeof import('@/lib/api')>()),
  api: {
    getStats: () => new Promise(() => {}),
    listRuns: () => new Promise(() => {}),
    listEvidence: () => new Promise(() => {}),
    costReport: async () => report(),
    analyticsSummary: async () => ({
      buckets: [{
        bucket: '2026-12-01', run_count: 2, failed_count: 0, model_call_count: 3, tool_call_count: 1,
        duration_samples: 0, duration_ms_p50: null, duration_ms_p95: null, duration_ms_max: null,
      }],
      totals: { run_count: 2, failed_count: 0, model_call_count: 3, tool_call_count: 1 },
      since: null, until: null, aggregate: { computable: true },
      ...gaps.value,
    }),
  },
  getConnection: () => ({ token: 'tok', base: 'http://nova.test' }),
}));

import AnalyticsTab from '@/components/dashboard/tabs/AnalyticsTab';
import HomeTab from '@/components/dashboard/tabs/HomeTab';
import CaptureGapNotice from '@/components/ui/CaptureGapNotice';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  gaps.value = {};
});

const GAPPED = /2 runs could not record every model or tool call/;

describe('totals over runs with a capture gap', () => {
  it('says so on Analytics and marks the call totals as at least', async () => {
    gaps.value = { runs_with_capture_gaps: 2 };
    render(<AnalyticsTab />);
    expect(await screen.findByText(GAPPED)).toBeTruthy();
    expect(screen.getByText('≥ 3')).toBeTruthy();
    expect(screen.getByText('≥ 1 tool calls')).toBeTruthy();
  });

  it('says so on Home, where calls and spend are lower bounds', async () => {
    gaps.value = { runs_with_capture_gaps: 2 };
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(
      JSON.stringify(url.includes('/api/cost/report') ? report() : {}),
    )));
    render(<HomeTab onNavigate={() => {}} />);
    expect(await screen.findByText(GAPPED)).toBeTruthy();
    expect(screen.getByText('≥ 3')).toBeTruthy();
    expect(screen.getByText('≥ $0.5000')).toBeTruthy();
  });

  it('leaves the totals as they are when no run has a gap', async () => {
    render(<AnalyticsTab />);
    expect(await screen.findByText('1 tool calls')).toBeTruthy();
    expect(screen.queryByText(/could not record|not checked/)).toBeNull();
    expect(screen.queryByText(/≥/)).toBeNull();
  });

  it('counts the runs that were not checked', () => {
    render(<CaptureGapNotice source={{ capture_gaps_unchecked_runs: 1 }} />);
    expect(screen.getByRole('status').textContent).toBe(
      '1 run was not checked for calls that could not be recorded.',
    );
  });
});
