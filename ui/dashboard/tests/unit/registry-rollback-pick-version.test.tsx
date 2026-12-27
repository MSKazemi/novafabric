/**
 * Registry "Roll back asset" dialog: when the server refuses to choose a version, the
 * dialog stays open, shows why, and lets the user name one of the versions the
 * refusal lists, with a warning on a version an operator archived.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const rollbackAsset = vi.fn();

vi.mock('@/lib/api', () => ({
  api: { rollbackAsset: (...a: unknown[]) => rollbackAsset(...a) },
  getConnection: () => ({ token: null, base: '' }),
  ServeApiError: class ServeApiError extends Error {},
}));

import { RollbackDialog } from '@/components/dashboard/tabs/registry/LifecycleDialogs';
import { useRegistryActions } from '@/components/dashboard/tabs/registry/useRegistryActions';
import type { AssetSummary } from '@/lib/api';

const asset = { id: 'a-1', name: 'my-agent', version: '3.0.0', asset_type: 'agent' } as unknown as AssetSummary;
const noop = () => {};
const refresh = vi.fn(() => Promise.resolve());

function Harness() {
  const actions = useRegistryActions({
    assets: [asset], versionsByName: {}, onFlash: noop, refresh,
    selectedIds: new Set<string>(), setSelectedIds: noop, refetchSparkline: noop,
  });
  return (
    <>
      <button type="button" onClick={() => actions.onRollbackOpen(asset)}>open</button>
      <RollbackDialog
        target={actions.rollbackTarget}
        reason={actions.rollbackReason}
        setReason={actions.setRollbackReason}
        error={actions.rollbackError}
        versions={actions.rollbackVersions}
        toVersion={actions.rollbackTo}
        setToVersion={actions.setRollbackTo}
        busy={actions.rollbackBusy}
        onConfirm={actions.onRollbackConfirm}
        onCancel={() => actions.onRollbackOpen(null)}
      />
    </>
  );
}

beforeEach(() => {
  rollbackAsset.mockReset();
  refresh.mockClear();
});

describe('rollback dialog', () => {
  it('offers the versions of a refusal and restores the one picked', async () => {
    rollbackAsset.mockRejectedValueOnce(Object.assign(new Error('No previous production version found'), {
      body: {
        detail: 'No previous production version found',
        versions: [
          { version: '2.0.0', archived_by_operator: true },
          { version: '1.0.0', archived_by_operator: false },
        ],
      },
    }));
    rollbackAsset.mockResolvedValueOnce({
      ok: true, result: { archived_version: '3.0.0', restored_version: '2.0.0' },
    });
    render(<Harness />);
    fireEvent.click(screen.getByText('open'));
    expect(screen.queryByLabelText('Version to restore')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Roll back' }));

    const select = await screen.findByLabelText('Version to restore');
    expect(rollbackAsset).toHaveBeenLastCalledWith('my-agent', '', undefined, 'agent');
    expect(screen.getByRole('alert')).toHaveTextContent('No previous production version found');
    expect(select).toHaveAccessibleDescription('No previous production version found');
    expect(select).toHaveFocus();
    // Nothing is picked for the user, and the automatic choice is not offered again.
    expect(screen.getByRole('button', { name: 'Roll back' })).toBeDisabled();

    fireEvent.change(select, { target: { value: '1.0.0' } });
    expect(screen.queryByText(/An operator archived/)).toBeNull();
    fireEvent.change(select, { target: { value: '2.0.0' } });
    expect(screen.getByText(/An operator archived 2\.0\.0/)).toHaveAttribute('role', 'alert');
    expect(screen.getByText(/nova rollback my-agent --to 2\.0\.0 --type agent/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Roll back to 2.0.0' }));
    await waitFor(() => expect(refresh).toHaveBeenCalled());
    expect(rollbackAsset).toHaveBeenLastCalledWith('my-agent', '', '2.0.0', 'agent');
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
