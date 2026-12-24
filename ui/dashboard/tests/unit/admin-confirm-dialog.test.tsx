/**
 * The Admin tab's token confirmations were a hand-made overlay: no dialog role, no focus
 * trap, no Escape, and focus stayed behind it. They now use the dashboard's confirm dialog,
 * and focus returns to the button that opened it, also when the request fails.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const issueToken = vi.fn();
const revokeToken = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    issueToken: (...a: unknown[]) => issueToken(...a),
    revokeToken: (...a: unknown[]) => revokeToken(...a),
  },
}));

import { IssueTokenDialog, TokenRow } from '@/components/dashboard/tabs/admin/TokensPanel';

const TOKEN = { label: 'ci', fingerprint: 'fp-1', created_at: '2026-01-01T00:00:00Z', revoked: false };

beforeEach(() => {
  issueToken.mockReset();
  revokeToken.mockReset();
});

function openRevoke(onRevoked = vi.fn()) {
  render(<table><tbody><TokenRow token={TOKEN} onRevoked={onRevoked} /></tbody></table>);
  const opener = screen.getByRole('button', { name: 'revoke' });
  opener.focus();
  fireEvent.click(opener);
  return { opener, dialog: screen.getByRole('dialog', { name: 'Revoke token?' }) };
}

describe('Admin token confirmations', () => {
  it('opens a named modal dialog that holds focus and keeps Tab inside', () => {
    const { dialog } = openRevoke();
    expect(dialog.getAttribute('aria-modal')).toBe('true');
    expect(dialog.contains(document.activeElement)).toBe(true);
    const confirm = screen.getByRole('button', { name: 'Revoke' });
    confirm.focus();
    fireEvent.keyDown(window, { key: 'Tab' });
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Cancel' }));
    fireEvent.keyDown(window, { key: 'Tab', shiftKey: true });
    expect(document.activeElement).toBe(confirm);
  });

  it('Escape closes it, revokes nothing and gives focus back to the button', () => {
    const { opener } = openRevoke();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(revokeToken).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(opener);
  });

  it('stays open while the request runs, then a failure returns focus to the enabled button', async () => {
    let fail: (e: Error) => void = () => {};
    revokeToken.mockReturnValue(new Promise((_, reject) => { fail = reject; }));
    const { opener } = openRevoke();
    fireEvent.click(screen.getByRole('button', { name: 'Revoke' }));
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.getByRole('dialog', { name: 'Revoke token?' })).toBeTruthy();
    fail(new Error('refused'));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(screen.getByText('refused')).toBeTruthy();
    expect(document.activeElement).toBe(opener);
    expect(revokeToken).toHaveBeenCalledTimes(1);
  });

  it('Escape in the issue confirmation closes only the confirmation', () => {
    const onClose = vi.fn();
    render(<IssueTokenDialog onClose={onClose} onIssued={vi.fn()} />);
    const opener = screen.getByRole('button', { name: 'Issue token' });
    opener.focus();
    fireEvent.click(opener);
    expect(screen.getByRole('dialog', { name: 'Issue new token?' })).toBeTruthy();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(onClose).not.toHaveBeenCalled();
    expect(issueToken).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(opener);
  });

  it('moves focus to the copy button of the one-time value after issuing', async () => {
    issueToken.mockResolvedValue({ token: 'one-time', fingerprint: 'fp-2', warning: 'Shown once.' });
    render(<IssueTokenDialog onClose={vi.fn()} onIssued={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Issue token' }));
    fireEvent.click(screen.getByRole('button', { name: 'Issue' }));
    expect(await screen.findByText('one-time')).toBeTruthy();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'copy' }));
  });
});
