/** Registry trend column: a failed eval-history read is "unknown", not the blank of a never-evaluated asset. */
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getEvalHistory = vi.fn();

vi.mock('@/lib/api', () => ({
  api: { getEvalHistory: (...a: unknown[]) => getEvalHistory(...a) },
  getConnection: () => ({ token: null, base: '' }),
  ServeApiError: class ServeApiError extends Error {},
}));

import AssetList from '@/components/dashboard/tabs/registry/AssetList';
import { useSparklineHistory } from '@/components/dashboard/tabs/registry/useSparklineHistory';
import type { AssetSummary } from '@/lib/api';

const HISTORY = [{ eval_id: 'e1', suite_name: 's', passed: true, score: 1, run_at: '2026-12-01T00:00:00Z' }];
const asset = { id: 'a-1', name: 'my-agent', version: '1.0.0', asset_type: 'agent', status: 'development' } as unknown as AssetSummary;

beforeEach(() => { getEvalHistory.mockReset(); });

describe('useSparklineHistory', () => {
  it('keeps the reason of a failed read, and a retry clears it', async () => {
    getEvalHistory.mockRejectedValueOnce(new Error('503')).mockResolvedValue({ history: HISTORY });
    const { result } = renderHook(() => useSparklineHistory());
    act(() => result.current.refetch('a-1'));
    await waitFor(() => expect(result.current.sparklineErrors).toEqual({ 'a-1': '503' }));
    expect(result.current.sparklineHistory['a-1']).toBeUndefined();
    act(() => result.current.refetch('a-1'));
    await waitFor(() => expect(result.current.sparklineErrors).toEqual({}));
    expect(result.current.sparklineHistory['a-1']).toEqual(HISTORY);
  });
});

describe('AssetList trend cell', () => {
  const list = (over: Partial<Parameters<typeof AssetList>[0]>) => render(
    <AssetList
      visibleAssets={[asset]} loadedCount={1} totalAssets={1} selectedIds={new Set()} setSelectedIds={() => {}}
      sparklineHistory={{}} sparklineErrors={{}} onRetrySparkline={() => {}} rowRefCallback={() => {}}
      versionsByName={{ 'my-agent': ['1.0.0'] }} onEval={() => {}} onPromote={() => {}} onCompareOpen={() => {}}
      onRollback={() => {}} onApprovalOpen={() => {}} onUnregister={() => {}} bulkBusy={false} onBulkPromote={() => {}}
      hasMore={false} loadingMore={false} loadMore={() => {}} {...over}
    />,
  );
  const retry = () => screen.queryByRole('button', { name: /retry: eval trend of my-agent/ });

  beforeEach(() => {
    // The table is virtualized: give the scroller and rows a size in jsdom.
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
    vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(1024);
  });

  it('offers no promotion for an archived asset', () => {
    list({ visibleAssets: [{ ...asset, status: 'archived' }] });
    expect(screen.getByRole('button', { name: /promote →/ })).toBeDisabled();
  });

  it('says unknown and retries that asset', () => {
    const onRetrySparkline = vi.fn();
    list({ sparklineErrors: { 'a-1': '503' }, onRetrySparkline });
    expect(retry()).toHaveTextContent('unknown, retry');
    fireEvent.click(retry()!);
    expect(onRetrySparkline).toHaveBeenCalledWith('a-1');
  });

  it('words a refused trend read as refused', () => {
    list({ sparklineErrors: { 'a-1': 'Refused by the server (HTTP 403): no scope' } });
    expect(retry()).toHaveAttribute('title', 'Refused: the eval history: Refused by the server (HTTP 403): no scope');
  });

  it('marks an earlier trend as not current', () => {
    list({ sparklineHistory: { 'a-1': HISTORY }, sparklineErrors: { 'a-1': '503' } });
    expect(retry()).toHaveTextContent('not current, retry');
    expect(screen.getByLabelText('Eval trend sparkline: 1 passed, 0 failed')).toBeInTheDocument();
  });

  it('adds nothing for an asset that was never evaluated', () => {
    list({ sparklineHistory: { 'a-1': [] } });
    expect(retry()).toBeNull();
  });

  it('holds the column names and the rows in one table', () => {
    list({});
    const table = screen.getByRole('table');
    expect(within(table).getByRole('columnheader', { name: 'Asset' })).toBeInTheDocument();
    expect(within(table).getByRole('checkbox', { name: /^Select my-agent/ })).toBeInTheDocument();
  });
});
