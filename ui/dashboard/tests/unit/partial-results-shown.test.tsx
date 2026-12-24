/**
 * The server says when a result is partial: a delete or erasure that left data behind,
 * a cost total that leaves runs out, an eval pair that cannot be compared. Each screen
 * has to say it too, or the partial result reads as a complete one.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const run = {
  run_id: 'RUN1', status: 'success', created_at: '2026-09-20T00:00:00Z', finished_at: null,
  duration_ms: 5, exit_code: 0, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
  command: ['python'], novafabric_version: null, capsule_path: '/c/RUN1',
};

const deleteRun = vi.fn();
const erasureStatus = vi.fn();
const costReport = vi.fn();
const evalCompare = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    deleteRun: (...a: unknown[]) => deleteRun(...a),
    erasureStatus: (...a: unknown[]) => erasureStatus(...a),
    costReport: (...a: unknown[]) => costReport(...a),
    evalCompare: (...a: unknown[]) => evalCompare(...a),
    costPricing: async () => ({ pricing: [], source: 's', note: '' }),
    listRuns: async () => ({ runs: [] }),
    listEvidence: async () => ({ total: 0, count: 0, bundles: [] }),
    getStats: async () => ({
      run_count: 1, failed_run_count: 0, passed_run_count: 1,
      asset_count: 0, pending_eval_count: 0, production_asset_count: 0,
    }),
    searchRuns: async (q: { status?: string }) => ({
      items: q.status ? [] : [run], next_cursor: null, total_approx: q.status ? 0 : 1,
    }),
    filterRuns: vi.fn(),
    getRun: vi.fn(),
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
import GdprErasurePanel from '@/components/dashboard/tabs/compliance/GdprErasurePanel';
import EvalComparePanel from '@/components/dashboard/tabs/governance/EvalComparePanel';

const report = (notes: Record<string, unknown>, totals: Record<string, unknown> = {}) => ({
  ok: true, backend: 'clickhouse', run_id: null, days: 7, note: '',
  totals: { input_tokens: 10, completion_tokens: 5, cost_usd: 0.5, ...totals },
  by_model: [{ model_id: 'm', calls: 3 }],
  aggregate: { computable: true, value: 0.5, notes },
});

let homeReport: unknown;

beforeEach(() => {
  [deleteRun, erasureStatus, costReport, evalCompare].forEach((f) => f.mockReset());
  window.history.replaceState({}, '', '/dashboard?tab=runs');
  vi.stubGlobal('fetch', vi.fn(async (url: string) => (
    url.includes('/api/cost/report')
      ? { ok: true, json: async () => homeReport }
      : { ok: false, json: async () => ({}) }
  )));
  // The run list is virtualized: in a 0 px scroller it draws no row.
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('delete that left bytes on disk', () => {
  const remove = async (onFlash: () => void) => {
    render(<RunsTab onFlash={onFlash} refreshTick={0} />);
    fireEvent.click(await screen.findByRole('button', { name: 'delete' }));
    fireEvent.click(screen.getByRole('button', { name: 'Delete capsule' }));
  };

  it('says so, and flashes no success', async () => {
    deleteRun.mockResolvedValue({ ok: true, run_id: 'RUN1', note: '', residue: '.deleting-RUN1' });
    const onFlash = vi.fn();
    await remove(onFlash);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Erasure is incomplete');
    expect(alert).toHaveTextContent('.deleting-RUN1');
    expect(onFlash).not.toHaveBeenCalledWith('success', expect.anything());
  });

  it('flashes success when nothing was left', async () => {
    deleteRun.mockResolvedValue({ ok: true, run_id: 'RUN1', note: '' });
    const onFlash = vi.fn();
    await remove(onFlash);
    await waitFor(() => expect(onFlash).toHaveBeenCalledWith('success', 'Capsule RUN1 deleted'));
    expect(screen.queryByText(/Erasure is incomplete/)).toBeNull();
  });
});

describe('erasure status', () => {
  const check = async (extra: Record<string, unknown>) => {
    erasureStatus.mockResolvedValue({
      cap003_enabled: false, requests: [{ state: 'COMPLETED' }], ...extra,
    });
    render(<GdprErasurePanel runIds={[]} />);
    fireEvent.click(screen.getByRole('button', { name: 'Check Status' }));
    await screen.findByText('Requests: 1');
  };

  it('names the stores that are not cleared', async () => {
    await check({ not_erased: ['local-spool'] });
    expect(screen.getByRole('alert')).toHaveTextContent('local-spool');
  });

  it('says nothing extra when the server names none', async () => {
    await check({});
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('cost total that leaves runs out', () => {
  it('Cost tab marks it as a lower bound', async () => {
    costReport.mockResolvedValue(
      report({ cost_is_lower_bound: true, unreadable_runs: 2 }, { unreadable_runs: 2 }),
    );
    render(<CostTab />);
    expect(await screen.findByTestId('cost-incomplete')).toHaveTextContent('2 run(s)');
    expect(screen.getByText('≥ $0.5000')).toBeTruthy();
  });

  it('Cost tab says when the runs could not be checked', async () => {
    costReport.mockResolvedValue(report({ unreadable_runs_checked: false }));
    render(<CostTab />);
    expect(await screen.findByTestId('cost-unchecked')).toHaveTextContent('may be incomplete');
  });

  it('Cost tab shows a whole total bare', async () => {
    costReport.mockResolvedValue(report({}));
    render(<CostTab />);
    expect(await screen.findByText('$0.5000')).toBeTruthy();
    expect(screen.queryByTestId('cost-incomplete')).toBeNull();
    expect(screen.queryByTestId('cost-unchecked')).toBeNull();
  });

  it('Home marks the total and the call count as lower bounds', async () => {
    homeReport = report({ cost_is_lower_bound: true, unreadable_runs: 2 });
    render(<HomeTab onNavigate={() => {}} />);
    expect(await screen.findByText('7d spend — lower bound')).toBeTruthy();
    expect(screen.getByText('≥ $0.5000')).toBeTruthy();
    expect(screen.getByText('≥ 3')).toBeTruthy();
  });

  it('Home shows a whole total bare', async () => {
    homeReport = report({});
    render(<HomeTab onNavigate={() => {}} />);
    expect(await screen.findByText('7d spend')).toBeTruthy();
    expect(screen.getByText('$0.5000')).toBeTruthy();
  });
});

describe('eval results that cannot be compared', () => {
  const compare = async (comparable: boolean) => {
    evalCompare.mockResolvedValue({
      ok: true, comparable, regression_detected: false,
      summary: comparable ? 'No regression detected.' : "Cannot compare: suite_version '1' != '2'.",
      metrics: [{
        name: 'acc', baseline_value: 0.5, candidate_value: 0.9, delta: 0.4,
        relative_delta: 0.8, p_value: null, significant: false, improved: true,
      }],
    });
    render(<EvalComparePanel />);
    fireEvent.change(screen.getByLabelText('Baseline EvalResult JSON'), { target: { value: '{}' } });
    fireEvent.change(screen.getByLabelText('Candidate EvalResult JSON'), { target: { value: '{}' } });
    fireEvent.click(screen.getByRole('button', { name: 'Compare' }));
    await screen.findByText('acc');
  };

  it('gives no per-metric verdict', async () => {
    await compare(false);
    expect(screen.getByText('not judged')).toBeTruthy();
    expect(screen.queryByText('improved')).toBeNull();
  });

  it('keeps the verdict for a comparable pair', async () => {
    await compare(true);
    expect(screen.getByText('improved')).toBeTruthy();
    expect(screen.queryByText('not judged')).toBeNull();
  });
});
