/**
 * Lineage tab: after a good load, a failed reload (a new "Show" limit, the refresh
 * button, the global tick) kept the old edges and their count on screen and dropped
 * the error, so the page read as the answer to the new request. The tab now says the
 * edges are from the last successful load.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const edges = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    edges: (...a: unknown[]) => edges(...a),
    listAssets: vi.fn(async () => ({ assets: [] })),
  },
}));

// The explorer and the investigation bar are tested on their own; keep this test on the tab.
vi.mock('@/components/dashboard/tabs/lineage/LineageExplorer', () => ({
  default: ({ loadedCount }: { loadedCount: number }) => <div data-testid="explorer">{loadedCount}</div>,
}));
vi.mock('@/components/dashboard/tabs/lineage/LineageInvestigationBar', () => ({
  default: () => null,
}));

import LineageTab from '@/components/dashboard/tabs/LineageTab';

function page(n: number) {
  return {
    edges: Array.from({ length: n }, (_, i) => ({
      edge_id: `e${i}`, edge_type: 'produced_by', source: `a${i}`, target: `b${i}`,
      capsule_run_id: 'run-1', confidence: 1, created_at: '2026-12-01T00:00:00Z', direction: 'out',
    })),
    count: n,
    total: n,
    truncated: false,
  };
}

beforeEach(() => {
  edges.mockReset();
});

describe('LineageTab reload failure', () => {
  it('shows no warning after a successful load', async () => {
    edges.mockResolvedValue(page(2));
    render(<LineageTab refreshTick={0} />);
    expect(await screen.findByTestId('explorer')).toHaveTextContent('2');
    expect(screen.queryByText(/Reload failed/)).toBeNull();
  });

  it('says the edges are stale when a reload for a new limit fails', async () => {
    edges.mockResolvedValueOnce(page(2)).mockRejectedValueOnce(new Error('502 Bad Gateway'));
    render(<LineageTab refreshTick={0} />);
    await screen.findByTestId('explorer');
    fireEvent.change(screen.getByDisplayValue('100'), { target: { value: '500' } });
    await waitFor(() => expect(edges).toHaveBeenLastCalledWith(500));
    const warning = await screen.findByText(/Reload failed \(502 Bad Gateway\)/);
    expect(warning).toHaveAttribute('role', 'alert');
    expect(warning.textContent).toContain('2 edges');
    // The last edges stay visible under the warning.
    expect(screen.getByTestId('explorer')).toHaveTextContent('2');
  });

  it('clears the warning when the next reload succeeds', async () => {
    edges
      .mockResolvedValueOnce(page(1))
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce(page(1));
    render(<LineageTab refreshTick={0} />);
    await screen.findByTestId('explorer');
    fireEvent.click(screen.getByRole('button', { name: 'refresh' }));
    await screen.findByText(/Reload failed \(boom\)/);
    fireEvent.click(screen.getByRole('button', { name: 'refresh' }));
    await waitFor(() => expect(screen.queryByText(/Reload failed/)).toBeNull());
  });

  it('a first load that fails shows the error box, not an empty explorer', async () => {
    edges.mockRejectedValue(new Error('connection refused'));
    render(<LineageTab refreshTick={0} />);
    expect(await screen.findByText(/connection refused/)).toBeTruthy();
    expect(screen.queryByTestId('explorer')).toBeNull();
  });
});
