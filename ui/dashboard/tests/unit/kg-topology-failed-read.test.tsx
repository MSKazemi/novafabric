/**
 * KG Multi-Layer Topology panel:
 * - an ok:false body without an `error` field showed nothing (no counts, no message);
 * - a failed refresh kept the last counts on screen without saying they are not current.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const kgTopology = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { kgTopology: (...a: unknown[]) => kgTopology(...a) },
}));

import TopologyLayerPanel from '@/components/dashboard/tabs/kg/TopologyLayerPanel';

const GOOD = {
  ok: true,
  nodes: [],
  edges: [],
  node_counts: { Agent: 3 },
  edge_counts: { CALLS: 2 },
};

beforeEach(() => {
  kgTopology.mockReset();
});

describe('TopologyLayerPanel failed reads', () => {
  it('an ok:false body without an error field still says the query failed', async () => {
    kgTopology.mockResolvedValue({ ok: false, nodes: [], edges: [], node_counts: {}, edge_counts: {} });
    render(<TopologyLayerPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Load topology' }));
    expect(await screen.findByText('the server reported a failure (ok: false)')).toBeTruthy();
  });

  it("an ok:false body's own error is shown as before", async () => {
    kgTopology.mockResolvedValue({ ok: false, error: 'kuzu not installed', nodes: [], edges: [], node_counts: {}, edge_counts: {} });
    render(<TopologyLayerPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Load topology' }));
    expect(await screen.findByText('kuzu not installed')).toBeTruthy();
  });

  it('a failed refresh says the counts shown are from the last good load', async () => {
    kgTopology.mockResolvedValueOnce(GOOD).mockRejectedValueOnce(new Error('502 Bad Gateway'));
    render(<TopologyLayerPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Load topology' }));
    expect(await screen.findByText(/3 nodes/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(
      await screen.findByText('502 Bad Gateway — the counts below are from the last successful load'),
    ).toBeTruthy();
  });

  it('a refresh the server answers with ok:false clears the counts (as docs/dashboard.md says)', async () => {
    kgTopology
      .mockResolvedValueOnce(GOOD)
      .mockResolvedValueOnce({ ok: false, error: 'kuzu offline', nodes: [], edges: [], node_counts: {}, edge_counts: {} });
    render(<TopologyLayerPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Load topology' }));
    expect(await screen.findByText(/3 nodes/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByText('kuzu offline')).toBeTruthy();
    expect(screen.queryByText(/3 nodes/)).toBeNull();
    expect(screen.queryByText(/from the last successful load/)).toBeNull();
  });

  it('a failed first load shows the plain error', async () => {
    kgTopology.mockRejectedValue(new Error('connection refused'));
    render(<TopologyLayerPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Load topology' }));
    expect(await screen.findByText('connection refused')).toBeTruthy();
  });

  it('a good load shows no error', async () => {
    kgTopology.mockResolvedValue(GOOD);
    render(<TopologyLayerPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Load topology' }));
    await waitFor(() => expect(kgTopology).toHaveBeenCalled());
    expect(await screen.findByText(/3 nodes/)).toBeTruthy();
    expect(screen.queryByText(/the server reported a failure/)).toBeNull();
  });
});
