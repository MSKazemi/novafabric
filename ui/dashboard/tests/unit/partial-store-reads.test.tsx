/**
 * With no runs index the server reads a bounded number of capsules and says what it
 * left out (`truncation` on the run search, a refused cost total). The screen has to
 * say it too: a smaller count with nothing beside it reads as the whole store.
 */
import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const CUT = {
  read: 2000, on_disk: 2500,
  reason: 'only 2000 of the 2500 capsules on disk were read',
  remedy: 'rebuild the runs index',
};
const run = {
  run_id: 'FIRST', status: 'success', created_at: '2026-09-20T00:00:00Z', finished_at: null,
  duration_ms: 5, exit_code: 0, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
  command: ['python'], novafabric_version: null, capsule_path: '/c/FIRST',
};

const searchRuns = vi.fn();
const costReport = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    searchRuns: (q: unknown) => searchRuns(q),
    filterRuns: vi.fn(),
    getRun: vi.fn(),
    getStats: async () => ({
      run_count: null, failed_run_count: null, passed_run_count: null,
      asset_count: 0, pending_eval_count: 0, production_asset_count: 0,
    }),
    listRuns: async () => ({ runs: [] }),
    listEvidence: async () => ({ total: 0, count: 0, bundles: [] }),
    costPricing: async () => ({ pricing: [], source: 's', note: '' }),
    costReport: (q: unknown) => costReport(q),
    suggestFilterValues: async () => ({ dimension: '', values: [], truncated: false, since: '', until: '' }),
    analyticsSummary: async () => ({
      buckets: [],
      totals: { run_count: 0, failed_count: 0, model_call_count: 0, tool_call_count: 0 },
      since: null,
      until: null,
      aggregate: { computable: true, value: {}, notes: { source: 'runs_cache' } },
    }),
  },
  FILTER_DIMENSIONS: ['status', 'model'],
  getConnection: () => ({ token: 't', base: '' }),
  openManagedRunStream: () => ({ close: () => {} }),
  ServeApiError: class ServeApiError extends Error {},
}));

import CostTab from '@/components/dashboard/tabs/CostTab';
import HomeTab from '@/components/dashboard/tabs/HomeTab';
import RunsTab from '@/components/dashboard/tabs/RunsTab';

const page = (q: { status?: string }, truncation?: typeof CUT) => ({
  items: q.status ? [] : [run], next_cursor: null, total_approx: q.status ? 0 : 1, truncation,
});

const refusedReport = {
  ok: true, backend: 'capsules', run_id: null, days: 7, totals: null, by_model: [],
  aggregate: {
    computable: false, condition: 'truncated_source',
    reason: '2500 capsules with model calls, at most 2000 are read', remedy: 'choose a shorter window',
  },
};

beforeEach(() => {
  searchRuns.mockReset();
  costReport.mockReset();
  window.history.replaceState({}, '', '/dashboard?tab=runs');
  vi.stubGlobal('fetch', vi.fn(async (url: string) => (
    url.includes('/api/cost/report')
      ? { ok: true, json: async () => refusedReport }
      : { ok: false, json: async () => ({}) }
  )));
});
afterEach(() => vi.unstubAllGlobals());

describe('Runs tab over part of the store', () => {
  it('says what was not read, and gives no store-wide count', async () => {
    searchRuns.mockImplementation(async (q: { status?: string }) => page(q, CUT));
    const onCountChange = vi.fn();
    render(<RunsTab onFlash={() => {}} refreshTick={0} onCountChange={onCountChange} />);
    const notice = await screen.findByTestId('runs-truncation');
    expect(notice).toHaveTextContent(CUT.reason);
    expect(notice).toHaveTextContent(CUT.remedy);
    await waitFor(() => expect(screen.getByTestId('failed-strip-totals'))
      .toHaveTextContent('at least 0 failure · at least 0 error'));
    expect(screen.getByText(/among the capsules read/)).toBeTruthy();
    expect(onCountChange).not.toHaveBeenCalled();
  });

  it('says nothing when every capsule was read', async () => {
    searchRuns.mockImplementation(async (q: { status?: string }) => page(q));
    const onCountChange = vi.fn();
    render(<RunsTab onFlash={() => {}} refreshTick={0} onCountChange={onCountChange} />);
    await waitFor(() => expect(screen.getByTestId('failed-strip-totals'))
      .toHaveTextContent('about 0 failure'));
    expect(screen.queryByTestId('runs-truncation')).toBeNull();
    expect(onCountChange).toHaveBeenCalledWith(1);
  });
});

describe('cost over part of the store', () => {
  it('Home shows no call count beside a total that was not computed', async () => {
    render(<HomeTab onNavigate={() => {}} />);
    const label = await screen.findByText(/7d spend — 2500 capsules/);
    const card = label.closest('button') ?? document.body;
    expect(card.textContent).toContain('—model calls');
  });

  it('Cost tab gives the reason and the way to a full total', async () => {
    costReport.mockResolvedValue(refusedReport);
    render(<CostTab />);
    const notice = await screen.findByTestId('cost-refusal');
    expect(notice).toHaveTextContent('2500 capsules');
    expect(notice).toHaveTextContent('Choose a shorter window.');
  });
});
