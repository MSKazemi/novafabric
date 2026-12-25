/**
 * A refresh the server refuses (401 or 403) removes what an earlier read showed: the reader may no
 * longer see it. Any other failure keeps it and says Stale.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { listHolds, listTokens, listRoles, issueToken, edges, listAssets } = vi.hoisted(() => ({
  listHolds: vi.fn(), listTokens: vi.fn(), listRoles: vi.fn(), issueToken: vi.fn(), edges: vi.fn(), listAssets: vi.fn(),
}));
vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    listHolds: () => listHolds(),
    listTokens: () => listTokens(),
    listRoles: () => listRoles(),
    issueToken: (label: string) => issueToken(label),
    edges: () => edges(),
    listAssets: () => listAssets(),
    adminApiKeys: async () => ({ keys: [] }),
    getSuggestions: async () => ({ suggestions: [] }),
  },
}));

import AdminTab from '@/components/dashboard/tabs/AdminTab';
import HoldsTab from '@/components/dashboard/tabs/HoldsTab';
import LineageTab from '@/components/dashboard/tabs/LineageTab';
import { useAssetsPage } from '@/components/dashboard/tabs/registry/useAssetsPage';
import { ServeApiError } from '@/lib/api';
import { ToastProvider } from '@/lib/ToastContext';

const REFUSALS = [
  ['401', new ServeApiError(401, 'the server refused this request')],
  ['403', new ServeApiError(403, 'scope admin required')],
] as const;

const HOLDS = {
  total_active: 1,
  registries: [{
    name: 'main',
    holds: [{ hold_id: 'hold-77', registry: 'main', reason: 'litigation', duration_days: null, created_at: '2026-10-01T00:00:00', released_at: null }],
  }],
};
const TOKENS = {
  session_token_fingerprint: 'fp-session',
  tokens: [{ fingerprint: 'fp-old', label: 'old-laptop', created_at: '2026-10-01T00:00:00', revoked_at: null }],
};
const ROLES = { server_mode: true, roles: [{ subject: 's', role: 'admin' }], message: '' };

beforeEach(() => {
  for (const mock of [listHolds, listTokens, listRoles, issueToken, edges, listAssets]) mock.mockReset();
  listRoles.mockResolvedValue(ROLES);
  listAssets.mockResolvedValue({ assets: [] });
  window.history.replaceState(null, '', '/');
});

describe.each(REFUSALS)('a refresh refused with %s', (_status, refused) => {
  it('Holds: the holds and the sidebar count go', async () => {
    listHolds.mockResolvedValueOnce(HOLDS).mockRejectedValue(refused);
    const onCountChange = vi.fn();
    const { container } = render(<HoldsTab refreshTick={0} onCountChange={onCountChange} />);
    await screen.findByText('hold-77');
    fireEvent.click(screen.getByRole('button', { name: 'refresh' }));
    expect(await screen.findByText('Refused: legal holds')).toBeInTheDocument();
    expect(screen.queryByText('hold-77')).toBeNull();
    expect(container).not.toHaveTextContent(/no active|last successful load/i);
    expect(onCountChange).toHaveBeenLastCalledWith(undefined);
  });

  it('Admin: tokens, fingerprint and roles go; the one-time token just issued stays', async () => {
    listTokens.mockResolvedValueOnce(TOKENS).mockRejectedValue(refused);
    issueToken.mockResolvedValue({ token: 'nf_one_time_value', fingerprint: 'fp-new', warning: 'Shown once.' });
    const { container } = render(<ToastProvider><AdminTab /></ToastProvider>);
    await screen.findByText('old-laptop');
    fireEvent.click(screen.getByRole('button', { name: '+ issue token' }));
    fireEvent.click(screen.getByRole('button', { name: 'Issue token' }));
    fireEvent.click(screen.getByRole('button', { name: 'Issue' }));
    expect(await screen.findByText('Refused: tokens and roles')).toBeInTheDocument();
    expect(screen.getByText('nf_one_time_value')).toBeInTheDocument();
    expect(screen.queryByText('old-laptop')).toBeNull();
    expect(screen.queryByText('fp-session')).toBeNull();
    expect(container).not.toHaveTextContent(/No tokens issued yet|role\(s\) assigned|requires server mode|last successful load/);
  });

  it('Lineage: the edges and the sidebar count go', async () => {
    edges.mockResolvedValueOnce({ edges: [], count: 0, total: 0, truncated: false }).mockRejectedValue(refused);
    const onCountChange = vi.fn();
    const view = render(<LineageTab refreshTick={0} onCountChange={onCountChange} />);
    await screen.findByRole('heading', { name: 'Lineage explorer' });
    view.rerender(<LineageTab refreshTick={1} onCountChange={onCountChange} />);
    expect(await screen.findByText('Refused: the lineage edges')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Lineage explorer' })).toBeNull();
    expect(onCountChange).toHaveBeenLastCalledWith(undefined);
  });

  it('Registry: the assets, the selection and the sidebar count go', async () => {
    listAssets.mockResolvedValueOnce({ assets: [{ id: 'a1' }], total: 1, has_more: false }).mockRejectedValue(refused);
    const onCountChange = vi.fn();
    let page!: ReturnType<typeof useAssetsPage>;
    function Probe() {
      page = useAssetsPage({ refreshTick: 0, onCountChange });
      return null;
    }
    render(<Probe />);
    await waitFor(() => expect(page.assets).toHaveLength(1));
    act(() => page.setSelectedIds(new Set(['a1'])));
    await act(() => page.refresh());
    expect(page.assets).toBeNull();
    expect(page.selectedIds.size).toBe(0);
    expect(page.totalAssets).toBe(0);
    expect(page.error).toContain(refused.message);
    expect(onCountChange).toHaveBeenLastCalledWith(undefined);
  });
});

describe('around a refusal', () => {
  it('an answer to a request sent before it does not bring the holds back', async () => {
    let answerLate!: (v: unknown) => void;
    listHolds
      .mockResolvedValueOnce(HOLDS)
      .mockReturnValueOnce(new Promise((resolve) => { answerLate = resolve; }))
      .mockRejectedValueOnce(REFUSALS[1][1]);
    render(<HoldsTab refreshTick={0} />);
    await screen.findByText('hold-77');
    const refresh = screen.getByRole('button', { name: 'refresh' });
    fireEvent.click(refresh);
    fireEvent.click(refresh);
    await screen.findByText('Refused: legal holds');
    await act(async () => answerLate(HOLDS));
    expect(screen.queryByText('hold-77')).toBeNull();
    expect(screen.getByText('Refused: legal holds')).toBeInTheDocument();
  });

  it('Retry shows the holds again once the server allows it', async () => {
    listHolds.mockResolvedValueOnce(HOLDS).mockRejectedValueOnce(REFUSALS[1][1]).mockResolvedValue(HOLDS);
    render(<HoldsTab refreshTick={0} />);
    await screen.findByText('hold-77');
    fireEvent.click(screen.getByRole('button', { name: 'refresh' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Retry loading legal holds' }));
    expect(await screen.findByText('hold-77')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
