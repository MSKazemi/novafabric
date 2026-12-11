/**
 * Registry approvals dialog: a failed approvals read is an error, never a
 * healthy "0 approvals recorded / N required" (A23 — a failed load must not
 * look like an empty result). And an approval that was recorded is never
 * reported as "Approval failed" just because the list reload after it failed.
 */
import { act, render, renderHook, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getApprovals = vi.fn();
const approveAsset = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    getApprovals: (...a: unknown[]) => getApprovals(...a),
    approveAsset: (...a: unknown[]) => approveAsset(...a),
    getEvalHistory: () => Promise.resolve({ history: [] }),
  },
  getConnection: () => ({ token: null, base: '' }),
  ServeApiError: class ServeApiError extends Error {},
}));

import ApprovalsDialog from '@/components/dashboard/tabs/registry/ApprovalsDialog';
import { useRegistryActions } from '@/components/dashboard/tabs/registry/useRegistryActions';
import type { AssetSummary } from '@/lib/api';

const asset = { id: 'a-1', name: 'model/x', version: '1.0.0' } as unknown as AssetSummary;
const other = { id: 'a-2', name: 'model/y', version: '2.0.0' } as unknown as AssetSummary;

function dialog(props: Partial<Parameters<typeof ApprovalsDialog>[0]> = {}) {
  return render(
    <ApprovalsDialog
      asset={asset}
      approvals={[]}
      required={2}
      loading={false}
      role="reviewer"
      setRole={() => {}}
      note=""
      setNote={() => {}}
      busy={false}
      onSubmit={() => {}}
      onClose={() => {}}
      {...props}
    />,
  );
}

function hook(onFlash = vi.fn()) {
  return renderHook(() =>
    useRegistryActions({
      assets: [asset, other],
      versionsByName: {},
      onFlash,
      refresh: () => Promise.resolve(),
      selectedIds: new Set<string>(),
      setSelectedIds: () => {},
      refetchSparkline: () => {},
    }),
  );
}

beforeEach(() => {
  getApprovals.mockReset();
  approveAsset.mockReset();
});

describe('ApprovalsDialog', () => {
  it('shows the recorded count when the read succeeded', () => {
    dialog({ approvals: [{ role: 'reviewer', actor: 'ana', note: '', approved_at: '2026-12-01T10:00:00Z' }] });
    expect(screen.getByText('1 approval recorded / 2 required')).toBeInTheDocument();
    expect(screen.queryByTestId('approvals-load-error')).toBeNull();
  });

  it('shows "0 recorded" only for a genuinely empty, successful read', () => {
    dialog();
    expect(screen.getByText('0 approvals recorded / 2 required')).toBeInTheDocument();
  });

  it('a failed read shows the error and no count', () => {
    dialog({ error: 'Could not load approvals: 500 Internal Server Error' });
    expect(screen.getByRole('alert')).toHaveTextContent('Could not load approvals: 500 Internal Server Error');
    expect(screen.queryByText(/approvals? recorded \//)).toBeNull();
  });

  it('while loading, an earlier error is not shown', () => {
    dialog({ loading: true, error: 'Could not load approvals: boom' });
    expect(screen.getByText('Loading approvals…')).toBeInTheDocument();
    expect(screen.queryByTestId('approvals-load-error')).toBeNull();
  });
});

describe('useRegistryActions approvals', () => {
  it('a failed read sets an error instead of an empty "0 recorded" list', async () => {
    getApprovals.mockRejectedValueOnce(new Error('500 Internal Server Error'));
    const { result } = hook();
    await act(async () => { await result.current.onApprovalOpen(asset); });
    expect(result.current.approvalsError).toBe('Could not load approvals: 500 Internal Server Error');
    expect(result.current.approvals).toEqual([]);
    expect(result.current.approvalsLoading).toBe(false);
  });

  it('a failure stays visible even after an asset whose server said supported:false', async () => {
    getApprovals.mockResolvedValueOnce({ asset_id: 'a-2', approvals: [], required: 1, supported: false });
    getApprovals.mockRejectedValueOnce(new Error('network down'));
    const { result } = hook();
    await act(async () => { await result.current.onApprovalOpen(other); });
    expect(result.current.approvalsSupported).toBe(false);
    await act(async () => { await result.current.onApprovalOpen(asset); });
    // RegistryTab renders the dialog only when approvalsSupported is true.
    expect(result.current.approvalsSupported).toBe(true);
    expect(result.current.approvalsError).toBe('Could not load approvals: network down');
  });

  it('reopening after a failure clears the error on success', async () => {
    getApprovals.mockRejectedValueOnce(new Error('boom'));
    getApprovals.mockResolvedValueOnce({
      asset_id: 'a-1', required: 2, supported: true,
      approvals: [{ role: 'reviewer', actor: 'ana', note: '', approved_at: '2026-12-01T10:00:00Z' }],
    });
    const { result } = hook();
    await act(async () => { await result.current.onApprovalOpen(asset); });
    expect(result.current.approvalsError).not.toBeNull();
    await act(async () => { await result.current.onApprovalOpen(asset); });
    expect(result.current.approvalsError).toBeNull();
    expect(result.current.approvals).toHaveLength(1);
    expect(result.current.approvalsRequired).toBe(2);
  });

  it('a recorded approval whose reload fails is reported as recorded, not failed', async () => {
    getApprovals.mockResolvedValueOnce({ asset_id: 'a-1', approvals: [], required: 2, supported: true });
    approveAsset.mockResolvedValueOnce({ ok: true, asset_id: 'a-1', role: 'reviewer', result: {} });
    getApprovals.mockRejectedValueOnce(new Error('timeout'));
    const onFlash = vi.fn();
    const { result } = hook(onFlash);
    await act(async () => { await result.current.onApprovalOpen(asset); });
    await act(async () => { await result.current.onApproveSubmit(); });
    expect(onFlash).toHaveBeenCalledTimes(1);
    expect(onFlash).toHaveBeenCalledWith('success', 'Approval recorded for model/x@1.0.0');
    expect(result.current.approvalsError).toBe('Approval recorded, but the list could not be reloaded: timeout');
    expect(result.current.approveBusy).toBe(false);
  });

  it('a refused approval is still reported as failed, with no reload', async () => {
    getApprovals.mockResolvedValueOnce({ asset_id: 'a-1', approvals: [], required: 2, supported: true });
    approveAsset.mockRejectedValueOnce(new Error('403 Forbidden'));
    const onFlash = vi.fn();
    const { result } = hook(onFlash);
    await act(async () => { await result.current.onApprovalOpen(asset); });
    await act(async () => { await result.current.onApproveSubmit(); });
    expect(onFlash).toHaveBeenCalledWith('error', 'Approval failed: 403 Forbidden');
    expect(onFlash).not.toHaveBeenCalledWith('success', expect.anything());
    expect(getApprovals).toHaveBeenCalledTimes(1);
    expect(result.current.approveBusy).toBe(false);
  });
});
