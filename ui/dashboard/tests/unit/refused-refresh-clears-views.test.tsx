/**
 * The rule of refused-refresh-clears.test.tsx in the views that load with their own code: a read the
 * server refuses (401 or 403) removes what an earlier read showed, in the view and in the sidebar.
 */
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => Object.fromEntries([
  'audit', 'getStats', 'listRuns', 'listEvidence', 'analyticsSummary', 'kgStatus', 'kgTopology', 'aibomStatus',
  'fetchReport', 'getRun', 'getEvalHistory', 'diff',
].map((name) => [name, vi.fn()])) as Record<string, ReturnType<typeof vi.fn>>);
vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  getConnection: () => ({ token: null, base: 'http://127.0.0.1:4321' }),
  api: { ...mocks, reports: { catalog: async () => ({ reports: [] }), fetch: mocks.fetchReport } },
}));

import AnalyticsTab from '@/components/dashboard/tabs/AnalyticsTab';
import AuditTab from '@/components/dashboard/tabs/AuditTab';
import DiffTab from '@/components/dashboard/tabs/DiffTab';
import EvidenceTab from '@/components/dashboard/tabs/EvidenceTab';
import HomeTab from '@/components/dashboard/tabs/HomeTab';
import ReportsTab from '@/components/dashboard/tabs/ReportsTab';
import AIBOMStatusPanel from '@/components/dashboard/tabs/compliance/AIBOMStatusPanel';
import TopologyLayerPanel from '@/components/dashboard/tabs/kg/TopologyLayerPanel';
import { useSparklineHistory } from '@/components/dashboard/tabs/registry/useSparklineHistory';
import AggregateStrip from '@/components/dashboard/tabs/runs/AggregateStrip';
import { useRunDetail } from '@/components/dashboard/tabs/runs/useRunDetail';
import { ServeApiError } from '@/lib/api';
import { DIFF_PAGE_ITEMS } from '@/lib/diffPage';
import { ToastProvider } from '@/lib/ToastContext';
import { useSuggestions } from '@/lib/useSuggestions';

const REFUSALS = [
  ['401', new ServeApiError(401, 'the server refused this request')],
  ['403', new ServeApiError(403, 'scope audit required')],
] as const;
const BROKEN = new ServeApiError(503, 'the server is busy');

const ENTRY = {
  audit_id: 'a1', action: 'register_asset', cli_equivalent: 'nova register spec.yaml', result: 'ok',
  ts: '2026-09-01T00:00:00Z', actor_token_fp: 'fp', args: { path: 'secret-spec.yaml' },
};
const AUDIT = { entries: [ENTRY], count: 1, next_cursor: 40 };
const STATS = {
  run_count: 731, failed_run_count: 0, passed_run_count: 731, asset_count: 1, pending_eval_count: 0, production_asset_count: 0,
};
const SUMMARY = {
  buckets: [{
    bucket: '2026-12-01', run_count: 731, failed_count: 0, model_call_count: 0, tool_call_count: 0,
    duration_ms_p50: 1, duration_ms_p95: 1, duration_ms_max: 1, duration_samples: 1,
  }],
  totals: { run_count: 731, failed_count: 0, model_call_count: 0, tool_call_count: 0 }, since: null, until: null,
  aggregate: { computable: true, value: {}, notes: {} },
};

beforeEach(() => {
  for (const mock of Object.values(mocks)) mock.mockReset();
  mocks.listRuns.mockResolvedValue({ runs: [] });
  mocks.listEvidence.mockResolvedValue({ bundles: [], count: 0, total: 0 });
  sessionStorage.clear();
  window.history.replaceState(null, '', '/');
  // The tables are virtualised: without a size jsdom draws no row.
  for (const side of ['clientHeight', 'offsetHeight', 'clientWidth', 'offsetWidth'] as const) {
    vi.spyOn(HTMLElement.prototype, side, 'get').mockReturnValue(800);
  }
});

async function openAudit(onCountChange = vi.fn()) {
  const view = render(<AuditTab refreshTick={0} onCountChange={onCountChange} />);
  fireEvent.click(await screen.findByText('register_asset', { selector: 'code' }));
  expect(screen.getByText('secret-spec.yaml')).toBeInTheDocument();
  return { ...view, onCountChange };
}
function expectNoAudit(container: HTMLElement) {
  expect(container).not.toHaveTextContent(/register_asset|nova register|secret-spec|No audit entries|\b0 audit entries/);
  expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull();
}

describe.each(REFUSALS)('a read refused with %s', (_status, refused) => {
  it.each(['refresh', 'Load more'])('Audit: the entries, the open entry, the action names and the sidebar count go (%s)', async (button) => {
    mocks.audit.mockResolvedValueOnce(AUDIT).mockRejectedValue(refused);
    const { container, onCountChange } = await openAudit();
    fireEvent.click(screen.getByRole('button', { name: button }));
    expect(await screen.findByText('Refused: the audit log')).toBeInTheDocument();
    expect(container).toHaveTextContent(refused.message);
    expectNoAudit(container);
    expect(onCountChange).toHaveBeenLastCalledWith(undefined);
  });

  it('Home: the counts and the recent runs go', async () => {
    mocks.getStats.mockResolvedValueOnce(STATS).mockRejectedValueOnce(BROKEN).mockRejectedValue(refused);
    mocks.listRuns.mockResolvedValue({ runs: [{ run_id: 'RUN-HOME', command: ['python', 'secret-job.py'], status: 'success', created_at: '2026-12-01T00:00:00Z' }] });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const { container } = render(<HomeTab onNavigate={() => {}} />);
      await screen.findByText('Registry reachable');
      expect(container).toHaveTextContent(/731.*secret-job/);
      await act(() => vi.advanceTimersByTimeAsync(31_000));
      fireEvent.click(await screen.findByRole('button', { name: 'Retry loading status' }));
      await waitFor(() => expect(container).toHaveTextContent(refused.message));
      expect(container).not.toHaveTextContent(/731|secret-job|No runs yet|No failed runs/);
    } finally {
      vi.useRealTimers();
    }
  });

  it('Evidence: the sidebar count goes with the list', async () => {
    mocks.listEvidence.mockResolvedValueOnce({ bundles: [], count: 0, total: 4 }).mockRejectedValue(refused);
    const onCountChange = vi.fn();
    render(<ToastProvider><EvidenceTab onCountChange={onCountChange} /></ToastProvider>);
    await waitFor(() => expect(onCountChange).toHaveBeenLastCalledWith(4));
    fireEvent.keyDown(window, { key: 'r' });
    await screen.findByText(new RegExp(refused.message));
    expect(onCountChange).toHaveBeenLastCalledWith(undefined);
  });

  it('Analytics: the figures go', async () => {
    mocks.analyticsSummary.mockResolvedValueOnce(SUMMARY).mockRejectedValue(refused);
    const { container } = render(<ToastProvider><AnalyticsTab /></ToastProvider>);
    await waitFor(() => expect(container).toHaveTextContent('731'));
    fireEvent.click(screen.getByRole('button', { name: '7d' }));
    await waitFor(() => expect(container).toHaveTextContent(refused.message));
    expect(container).not.toHaveTextContent(/731|No runs in the selected window/);
  });

  it('Runs: the totals above the list go', async () => {
    mocks.analyticsSummary.mockResolvedValueOnce(SUMMARY).mockRejectedValue(refused);
    const props = { since: '', until: '', filterText: '', statusFilter: 'all', search: '' };
    const { rerender } = render(<AggregateStrip {...props} refreshTick={0} />);
    await screen.findByTestId('aggregate-totals');
    rerender(<AggregateStrip {...props} refreshTick={1} />);
    await screen.findByText(new RegExp(refused.message));
    expect(screen.queryByTestId('aggregate-totals')).toBeNull();
    expect(screen.queryByRole('img')).toBeNull();
  });

  it('Knowledge graph: the topology counts go, and nothing says they are below', async () => {
    mocks.kgTopology
      .mockResolvedValueOnce({ ok: true, nodes: [], edges: [], node_counts: { Agent: 3 }, edge_counts: {} })
      .mockRejectedValue(refused);
    const { container } = render(<TopologyLayerPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Load topology' }));
    await screen.findByText(/3 nodes/);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(container).toHaveTextContent(refused.message));
    expect(container).not.toHaveTextContent(/3 nodes|last successful/);
  });

  it('Compliance: the AI-SBOM coverage goes', async () => {
    mocks.aibomStatus.mockResolvedValueOnce({
      ok: true, regulation: 'CRA', cra_deadline: '2027-12-11', spec_version: 'x', capsule_directory: '', note: '', total_capsules: 731,
      capsules_with_aibom: 1, capsules_missing_aibom: 2, capsules_sealed_without_aibom: 0, capsules_invalid_aibom: 0, coverage_status: 'partial',
    }).mockRejectedValue(refused);
    const { container } = render(<AIBOMStatusPanel />);
    await screen.findByText('731');
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(container).toHaveTextContent(refused.message));
    expect(screen.queryByText('731')).toBeNull();
  });

  it('Reports: the rows and their notes go', async () => {
    mocks.fetchReport
      .mockResolvedValueOnce({ columns: ['team'], rows: [{ team: 'payments' }], count: 1, notes: ['about these rows'] })
      .mockRejectedValue(refused);
    const { container } = render(<ReportsTab />);
    await screen.findByText('payments');
    fireEvent.click(screen.getByRole('button', { name: 'Run report' }));
    await waitFor(() => expect(container).toHaveTextContent(refused.message));
    expect(container).not.toHaveTextContent(/payments|about these rows|No data matches/);
  });

  it('Registry: the trend of that asset goes, the others stay', async () => {
    mocks.getEvalHistory.mockResolvedValueOnce({ history: [1] }).mockResolvedValueOnce({ history: [2] }).mockRejectedValue(refused);
    const { result } = renderHook(() => useSparklineHistory());
    await act(async () => result.current.refetch('a1'));
    await act(async () => result.current.refetch('a2'));
    expect(Object.keys(result.current.sparklineHistory)).toEqual(['a1', 'a2']);
    await act(async () => result.current.refetch('a1'));
    expect(Object.keys(result.current.sparklineHistory)).toEqual(['a2']);
    expect(result.current.sparklineErrors.a1).toContain(refused.message);
  });

  it('a run read in parts: the parts already shown go when the next one is refused', async () => {
    const lists = { trace: [], transport_model_calls: [], tool_calls: [], lineage: [], assets: [] };
    const totals = { trace: 0, model_calls: 9_000, transport_model_calls: 0, tool_calls: 0, lineage: 0, assets: 0 };
    mocks.getRun.mockImplementation(async (_id: string, { limit, offset }: { limit: number; offset: number }) => {
      if (offset > 0) throw refused;
      const model_calls = Array.from({ length: limit }, (_, i) => ({ model_call_id: `MC-${i}` }));
      return { run_id: 'RUN-1', capsule_path: '', manifest: {}, inputs: [], outputs: [], ...lists, model_calls, page: { offset, limit, totals } };
    });
    const { result } = renderHook(() => useRunDetail('RUN-1'));
    // The hook asks for the next part by itself.
    await waitFor(() => expect(result.current.error).not.toBeNull());
    expect(mocks.getRun).toHaveBeenCalledTimes(2);
    expect(result.current.capsule).toBeNull();
    expect(result.current.error).toContain(refused.message);
  });

  function longDiff() {
    const pairs = Array.from({ length: DIFF_PAGE_ITEMS }, (_, i) => ({ changed: false, model_call_id_a: `MC-${i}`, model_call_id_b: `MC-${i}` }));
    const calls = { aligned: 9_000, changed: 0, added: 0, removed: 0, pairs };
    mocks.diff.mockImplementation(async (a: string, b: string, offset = 0) => {
      if (offset > 0) throw refused;
      return {
        run_a_id: a, run_b_id: b, summary: { changed: 0, added: 0, removed: 0 }, has_changes: false, complete: true,
        report: { run_a_id: a, run_b_id: b, env_changes: [], output_changes: [], model_call_pairs: pairs, tool_call_pairs: [], first_divergence: null },
        sections: { environment: { changes: [] }, outputs: { changes: [] }, model_calls: calls, tool_calls: { ...calls, aligned: 0, pairs: [] } },
        page: { offset, limit: DIFF_PAGE_ITEMS, totals: { model_calls: 9_000, tool_calls: 0 } },
      };
    });
    mocks.getRun.mockRejectedValue(new ServeApiError(413, 'too large'));
  }

  it('Diff: the comparison goes when its next part is refused', async () => {
    longDiff();
    render(<DiffTab />);
    fireEvent.change(screen.getByLabelText('Run A'), { target: { value: 'RUN-A' } });
    fireEvent.change(screen.getByLabelText('Run B'), { target: { value: 'RUN-B' } });
    fireEvent.click(screen.getByRole('button', { name: 'Diff' }));
    const part = await screen.findByTestId('comparison-part');
    fireEvent.click(within(part).getByRole('button'));
    expect(await screen.findByText(new RegExp(`Access refused \\(${refused.message}`))).toBeInTheDocument();
    expect(screen.queryByTestId('comparison-part')).toBeNull();
  });

  it('Diff of several runs: a run whose next part is refused keeps no comparison', async () => {
    longDiff();
    const { container } = render(<DiffTab initialIds={['RUN-A', 'RUN-B', 'RUN-C']} />);
    fireEvent.click(await within(await screen.findByTestId('comparison-part')).findByRole('button', { name: 'Load more' }));
    await waitFor(() => expect(container).toHaveTextContent(`Access refused (${refused.message}`));
    await waitFor(() => expect(screen.queryByTestId('comparison-part')).toBeNull());
    expect(container).toHaveTextContent('0 of 2 runs compared with the baseline. 2 could not be compared.');
  });

  it('suggestions for a field go', async () => {
    const load = vi.fn().mockResolvedValueOnce(['RUN-1']).mockRejectedValue(refused);
    const { result } = renderHook(() => useSuggestions(load));
    await waitFor(() => expect(result.current.values).toEqual(['RUN-1']));
    await act(async () => result.current.retry());
    expect(result.current.values).toEqual([]);
    expect(result.current.error).toContain(refused.message);
  });
});

describe('the audit log around a refusal', () => {
  it('any other failure keeps the entries and says they are not current', async () => {
    mocks.audit.mockResolvedValueOnce(AUDIT).mockRejectedValue(BROKEN);
    const { onCountChange } = await openAudit();
    fireEvent.click(screen.getByRole('button', { name: 'refresh' }));
    expect(await screen.findByText('Stale: could not refresh the audit log')).toBeInTheDocument();
    expect(screen.getByText('register_asset', { selector: 'code' })).toBeInTheDocument();
    expect(onCountChange).toHaveBeenLastCalledWith(1);
  });

  it('an answer to a request sent before it does not bring the entries back', async () => {
    let answerLate!: (v: unknown) => void;
    mocks.audit
      .mockResolvedValueOnce(AUDIT)
      .mockReturnValueOnce(new Promise((resolve) => { answerLate = resolve; }))
      .mockRejectedValueOnce(REFUSALS[1][1]);
    const { container } = await openAudit();
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
    fireEvent.click(screen.getByRole('button', { name: 'refresh' }));
    await screen.findByText('Refused: the audit log');
    await act(async () => answerLate(AUDIT));
    expect(screen.getByText('Refused: the audit log')).toBeInTheDocument();
    expectNoAudit(container);
  });

  it('keeps the chosen action filter, and Retry shows the entries again', async () => {
    mocks.audit.mockResolvedValueOnce(AUDIT).mockRejectedValueOnce(REFUSALS[1][1]).mockResolvedValue(AUDIT);
    await openAudit();
    const filter = screen.getByLabelText<HTMLSelectElement>('Filter audit entries by action');
    fireEvent.change(filter, { target: { value: 'register_asset' } });
    fireEvent.click(await screen.findByRole('button', { name: /^Retry/ }));
    expect(filter.value).toBe('register_asset');
    expect(await screen.findByText('$ nova register spec.yaml')).toBeInTheDocument();
    expect(mocks.audit).toHaveBeenLastCalledWith(200, { action: 'register_asset' });
  });
});
