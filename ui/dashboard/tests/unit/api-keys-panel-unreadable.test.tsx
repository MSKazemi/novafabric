/**
 * Decision A36 — an unreadable API-key store is shown as unreadable, never as
 * "No API keys". `GET /api/admin/api-keys` answers 200 with `keys: null`,
 * `total: null` and an `error`; a missing store is still `keys: []`.
 */
import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const adminApiKeys = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    adminApiKeys: (...a: unknown[]) => adminApiKeys(...a),
  },
}));

import ApiKeysPanel from '@/components/dashboard/tabs/admin/ApiKeysPanel';

const UNREADABLE = 'key store unreadable: reading the API-key store failed (details in the server log, error ref 0123456789ab)';

describe('ApiKeysPanel', () => {
  beforeEach(() => {
    adminApiKeys.mockReset();
  });

  it('shows the server error for an unreadable store and never "No API keys"', async () => {
    adminApiKeys.mockResolvedValue({ keys: null, total: null, truncated: false, error: UNREADABLE });
    render(<ApiKeysPanel />);
    await waitFor(() => expect(screen.getByText(UNREADABLE)).toBeTruthy());
    expect(screen.queryByText(/No API keys/)).toBeNull();
    expect(screen.queryByRole('table')).toBeNull();
  });

  it('names the store as unreadable even when the error text is missing', async () => {
    adminApiKeys.mockResolvedValue({ keys: null, total: null, truncated: false });
    render(<ApiKeysPanel />);
    await waitFor(() => expect(screen.getByText('key store unreadable')).toBeTruthy());
    expect(screen.queryByText(/No API keys/)).toBeNull();
  });

  it('still says "No API keys" for a store that is readable and empty', async () => {
    adminApiKeys.mockResolvedValue({ keys: [], total: 0, truncated: false });
    render(<ApiKeysPanel />);
    await waitFor(() => expect(screen.getByText(/No API keys/)).toBeTruthy());
    expect(screen.queryByText(/key store unreadable/)).toBeNull();
  });
});
