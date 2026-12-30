/**
 * Admin tab in the experimental five-area layout: three groups (Access, Diagnostics,
 * Maintenance) with links to each. The classic layout stays as it was.
 */
import { render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider } from '@/lib/ToastContext';
import { LAYOUT_KEY } from '@/lib/layout';

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    listTokens: vi.fn(async () => ({ session_token_fingerprint: 'fp-session', tokens: [] })),
    listRoles: vi.fn(async () => ({ server_mode: false, roles: [], message: '' })),
    adminApiKeys: vi.fn(async () => ({ keys: [] })),
  },
}));

import AdminTab from '@/components/dashboard/tabs/AdminTab';

const renderTab = async () => {
  render(<ToastProvider><AdminTab /></ToastProvider>);
  await screen.findByText('fp-session');
};

beforeEach(() => localStorage.clear());

describe('Admin tab groups', () => {
  it('are not drawn in the classic layout', async () => {
    await renderTab();
    expect(screen.queryByRole('navigation', { name: 'Admin sections' })).toBeNull();
    for (const name of ['Access', 'Diagnostics', 'Maintenance']) {
      expect(screen.queryByRole('heading', { name })).toBeNull();
    }
  });

  it('are three, each linked from the top, in the five-area layout', async () => {
    localStorage.setItem(LAYOUT_KEY, 'areas');
    await renderTab();
    const nav = screen.getByRole('navigation', { name: 'Admin sections' });
    for (const name of ['Access', 'Diagnostics', 'Maintenance']) {
      const href = within(nav).getByRole('link', { name }).getAttribute('href') ?? '';
      const target = document.getElementById(href.slice(1));
      expect(target?.textContent).toBe(name);
      // A link moves the keyboard to the heading only when the heading can take it.
      expect(target?.getAttribute('tabindex')).toBe('-1');
    }
  });

  it('hold the panels that belong to them', async () => {
    localStorage.setItem(LAYOUT_KEY, 'areas');
    await renderTab();
    const group = (name: string) => screen.getByRole('region', { name });
    expect(within(group('Access')).getByText('fp-session')).toBeTruthy();
    expect(within(group('Access')).getByText('Issued tokens')).toBeTruthy();
    expect(within(group('Diagnostics')).getByRole('button', { name: 'nova doctor' })).toBeTruthy();
    expect(within(group('Maintenance')).getByText('Alembic schema upgrade')).toBeTruthy();
  });
});
