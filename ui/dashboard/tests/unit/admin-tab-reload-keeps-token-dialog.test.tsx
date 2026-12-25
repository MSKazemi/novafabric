/**
 * Admin tab: any failed reload replaced the whole tab with an error box. The reload
 * right after issuing a token therefore unmounted the dialog that shows the one-time
 * token value: the token WAS issued, its value was lost, and the screen said "Error",
 * inviting a second issue. A failed reload now keeps the tab and says it is stale.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider } from '@/lib/ToastContext';

const listTokens = vi.fn();
const listRoles = vi.fn();
const issueToken = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    listTokens: (...a: unknown[]) => listTokens(...a),
    listRoles: (...a: unknown[]) => listRoles(...a),
    issueToken: (...a: unknown[]) => issueToken(...a),
    adminApiKeys: vi.fn(async () => ({ keys: [] })),
  },
}));

import AdminTab from '@/components/dashboard/tabs/AdminTab';

const TOKENS = { session_token_fingerprint: 'fp-session', tokens: [] };
const ROLES = { server_mode: false, roles: [], message: '' };

beforeEach(() => {
  listTokens.mockReset();
  listRoles.mockReset();
  issueToken.mockReset();
  listRoles.mockResolvedValue(ROLES);
});

function renderTab() {
  return render(<ToastProvider><AdminTab /></ToastProvider>);
}

describe('AdminTab reload failure', () => {
  it('keeps the one-time token on screen when the reload after issuing fails', async () => {
    listTokens.mockResolvedValueOnce(TOKENS).mockRejectedValueOnce(new Error('503 Service Unavailable'));
    issueToken.mockResolvedValue({ token: 'nf_one_time_value', fingerprint: 'fp-new', warning: 'Shown once.' });
    renderTab();
    fireEvent.click(await screen.findByRole('button', { name: '+ issue token' }));
    fireEvent.click(screen.getByRole('button', { name: 'Issue token' }));
    fireEvent.click(screen.getByRole('button', { name: 'Issue' }));
    await waitFor(() => expect(issueToken).toHaveBeenCalledWith('dashboard-issued'));
    // The reload after issuing failed ...
    expect(await screen.findByText('Stale: could not refresh tokens and roles')).toBeTruthy();
    expect(screen.getByText('503 Service Unavailable')).toBeTruthy();
    // ... but the token value is still shown, and nothing says the issue failed.
    expect(screen.getByText('nf_one_time_value')).toBeTruthy();
    expect(screen.queryByText(/^Could not load/)).toBeNull();
    // The last good session data stays visible under the warning.
    expect(screen.getByText('fp-session')).toBeTruthy();
  });

  it('clears the warning when the retry succeeds', async () => {
    listTokens
      .mockResolvedValueOnce(TOKENS)
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce(TOKENS);
    issueToken.mockResolvedValue({ token: 't', fingerprint: 'f', warning: 'w' });
    renderTab();
    fireEvent.click(await screen.findByRole('button', { name: '+ issue token' }));
    fireEvent.click(screen.getByRole('button', { name: 'Issue token' }));
    fireEvent.click(screen.getByRole('button', { name: 'Issue' }));
    await screen.findByText(/^Stale:/);
    fireEvent.click(screen.getByRole('button', { name: 'Retry loading tokens and roles' }));
    await waitFor(() => expect(screen.queryByText(/^Stale:/)).toBeNull());
  });

  it('a failed first load still shows the error box', async () => {
    listTokens.mockRejectedValue(new Error('connection refused'));
    renderTab();
    expect(await screen.findByText(/connection refused/)).toBeTruthy();
    expect(screen.queryByText('Admin Panel')).toBeNull();
  });
});
