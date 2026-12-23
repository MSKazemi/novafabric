/**
 * Time-travel returns edge rows (source_ref/target_ref), not nodes. The list read
 * ref/node_id and showed blank entries.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const timeTravel = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    edges: vi.fn(async () => ({ edges: [], count: 0, total: 0, truncated: false })),
    listAssets: vi.fn(async () => ({ assets: [] })),
    timeTravelLineage: (...a: unknown[]) => timeTravel(...a),
  },
}));
vi.mock('@/components/dashboard/tabs/lineage/LineageExplorer', () => ({ default: () => null }));
vi.mock('@/components/dashboard/tabs/lineage/LineageInvestigationBar', () => ({ default: () => null }));

import LineageTab from '@/components/dashboard/tabs/LineageTab';

const row = {
  edge_id: 'e1', edge_type: 'produced_by', confidence: 1, created_at: '2026-12-01T00:00:00Z',
  source_node_id: 'n1', source_kind: 'artifact', source_ref: 'out.txt',
  target_node_id: 'n2', target_kind: 'run', target_ref: 'run-1',
};

async function query(ancestors: unknown[]) {
  timeTravel.mockResolvedValue({ ref: 'run-1', at: '', depth: 5, supported: true, known: true, ancestors });
  render(<LineageTab refreshTick={0} />);
  fireEvent.click(await screen.findByText(/query provenance/));
  fireEvent.click(screen.getByRole('button', { name: 'Time-Travel' }));
  fireEvent.change(screen.getByPlaceholderText('asset-name@version or run_id'), { target: { value: 'run-1' } });
  const at = screen.getByLabelText('Time-travel point in time');
  fireEvent.change(at, { target: { value: '2026-12-02T00:00' } });
  fireEvent.keyDown(screen.getByPlaceholderText('asset-name@version or run_id'), { key: 'Enter' });
}

beforeEach(() => {
  timeTravel.mockReset();
});

describe('time-travel result list', () => {
  it('shows both ends and the type of each edge', async () => {
    await query([row]);
    expect(await screen.findByText('out.txt → run-1')).toBeInTheDocument();
    expect(screen.getByText('produced_by')).toBeInTheDocument();
    expect(screen.getByText(/1 edge at/)).toBeInTheDocument();
  });

  it('says there are no edges for an empty result', async () => {
    await query([]);
    expect(await screen.findByText('No edges found.')).toBeInTheDocument();
  });
});
