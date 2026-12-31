/** A list the server cut off is shown with a notice, never as the whole list. */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const adminApiKeys = vi.fn();
const kgEntityQueueList = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    adminApiKeys: (...a: unknown[]) => adminApiKeys(...a),
    kgEntityQueueList: (...a: unknown[]) => kgEntityQueueList(...a),
    kgEntityQueueStats: () => Promise.resolve({ ok: true, pending: 7, approved: 0, rejected: 0 }),
  },
  getConnection: () => ({ token: null, base: '' }),
  ServeApiError: class ServeApiError extends Error {},
}));

import ApiKeysPanel from '@/components/dashboard/tabs/admin/ApiKeysPanel';
import EntityQueuePanel from '@/components/dashboard/tabs/kg/EntityQueuePanel';
import ApprovalsDialog from '@/components/dashboard/tabs/registry/ApprovalsDialog';
import type { AssetSummary } from '@/lib/api';

const key = { key_id: 'k-1', owner: 'ana', roles: [], workspace: null, last_used_at: null, revoked: false };
beforeEach(() => {
  adminApiKeys.mockReset();
  kgEntityQueueList.mockReset();
});

describe('partial lists', () => {
  it('says how many API keys are left out', async () => {
    adminApiKeys.mockResolvedValue({ keys: [key], total: 3, truncated: true });
    render(<ApiKeysPanel />);
    await waitFor(() => expect(screen.getByTestId('api-keys-part').textContent).toContain('Showing 1 of 3 keys.'));
  });

  it('says how many review items are still pending beyond those listed', async () => {
    kgEntityQueueList.mockResolvedValue({ ok: true, count: 1, items: [{ item_id: 'i-1' }], total: 7, truncated: true });
    render(<EntityQueuePanel />);
    fireEvent.click(screen.getByRole('button', { name: /Refresh/ }));
    await waitFor(() => expect(screen.getByTestId('entity-queue-part').textContent).toContain('Showing 1 of 7 pending items.'));
  });

  it('counts every recorded approval, not only those listed', () => {
    render(
      <ApprovalsDialog
        asset={{ id: 'a-1', name: 'model/x', version: '1.0.0' } as unknown as AssetSummary}
        approvals={[{ role: 'reviewer', actor: 'ana', note: '', approved_at: '2026-12-01T10:00:00Z' }]}
        cutFrom={501}
        required={1}
        loading={false}
        role="reviewer"
        setRole={() => {}}
        note=""
        setNote={() => {}}
        busy={false}
        onSubmit={() => {}}
        onClose={() => {}}
      />,
    );
    expect(screen.getByText(/501 approvals recorded/)).toBeTruthy();
    expect(screen.getByTestId('approvals-part').textContent).toContain('newest 1 of 501');
  });
});
