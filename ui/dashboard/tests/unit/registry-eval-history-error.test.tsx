/**
 * Registry "Run evaluation suites" dialog: a failed eval-history read is an
 * error, never "No eval runs recorded yet for this asset." (A23 — a failed
 * load must not look like an empty result).
 */
import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getEvalHistory = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    getEvalHistory: (...a: unknown[]) => getEvalHistory(...a),
  },
  getConnection: () => ({ token: null, base: '' }),
  ServeApiError: class ServeApiError extends Error {},
}));

import { EvalDialog } from '@/components/dashboard/tabs/registry/LifecycleDialogs';
import { useRegistryActions } from '@/components/dashboard/tabs/registry/useRegistryActions';
import type { AssetSummary } from '@/lib/api';

const asset = { id: 'a-1', name: 'model/x', version: '1.0.0' } as unknown as AssetSummary;
const other = { id: 'a-2', name: 'model/y', version: '2.0.0' } as unknown as AssetSummary;
const EMPTY = 'No eval runs recorded yet for this asset.';

function dialog(props: Partial<Parameters<typeof EvalDialog>[0]> = {}) {
  return render(
    <EvalDialog
      target={asset}
      history={null}
      historyLoading={false}
      busy={false}
      onConfirm={() => {}}
      onCancel={() => {}}
      {...props}
    />,
  );
}

function hook() {
  return renderHook(() =>
    useRegistryActions({
      assets: [asset, other],
      versionsByName: {},
      onFlash: () => {},
      refresh: () => Promise.resolve(),
      selectedIds: new Set<string>(),
      setSelectedIds: () => {},
      refetchSparkline: () => {},
    }),
  );
}

beforeEach(() => {
  getEvalHistory.mockReset();
});

describe('EvalDialog history', () => {
  it('says "no eval runs" only for a successful, empty read', () => {
    dialog({ history: [] });
    expect(screen.getByText(EMPTY)).toBeInTheDocument();
    expect(screen.queryByTestId('eval-history-error')).toBeNull();
  });

  it('a failed read shows the error, not "no eval runs"', () => {
    dialog({ history: null, historyError: 'Could not load eval history: 503 Service Unavailable' });
    expect(screen.getByRole('alert')).toHaveTextContent('Could not load eval history: 503 Service Unavailable');
    expect(screen.queryByText(EMPTY)).toBeNull();
  });

  it('an error wins over a leftover history list', () => {
    dialog({ history: [], historyError: 'Could not load eval history: boom' });
    expect(screen.queryByText(EMPTY)).toBeNull();
    expect(screen.getByTestId('eval-history-error')).toBeInTheDocument();
  });

  it('while loading, no error and no empty state is shown', () => {
    dialog({ historyLoading: true, historyError: 'Could not load eval history: boom' });
    expect(screen.getByText('Loading history…')).toBeInTheDocument();
    expect(screen.queryByTestId('eval-history-error')).toBeNull();
    expect(screen.queryByText(EMPTY)).toBeNull();
  });
});

describe('useRegistryActions eval history', () => {
  it('a failed read sets an error and leaves the history unknown (null), not []', async () => {
    getEvalHistory.mockRejectedValueOnce(new Error('503 Service Unavailable'));
    const { result } = hook();
    act(() => { result.current.setEvalTarget(asset); });
    await waitFor(() => expect(result.current.evalHistoryLoading).toBe(false));
    await waitFor(() => expect(result.current.evalHistoryError).not.toBeNull());
    expect(result.current.evalHistoryError).toBe('Could not load eval history: 503 Service Unavailable');
    expect(result.current.evalHistory).toBeNull();
  });

  it('a successful read after a failure clears the error', async () => {
    getEvalHistory.mockRejectedValueOnce(new Error('boom'));
    getEvalHistory.mockResolvedValueOnce({ history: [] });
    const { result } = hook();
    act(() => { result.current.setEvalTarget(asset); });
    await waitFor(() => expect(result.current.evalHistoryError).not.toBeNull());
    act(() => { result.current.setEvalTarget(other); });
    await waitFor(() => expect(result.current.evalHistory).toEqual([]));
    expect(result.current.evalHistoryError).toBeNull();
  });

  it('closing the dialog clears the error', async () => {
    getEvalHistory.mockRejectedValueOnce(new Error('boom'));
    const { result } = hook();
    act(() => { result.current.setEvalTarget(asset); });
    await waitFor(() => expect(result.current.evalHistoryError).not.toBeNull());
    act(() => { result.current.setEvalTarget(null); });
    expect(result.current.evalHistoryError).toBeNull();
    expect(result.current.evalHistory).toBeNull();
  });
});
