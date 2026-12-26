/**
 * Policy tab → Capture Level Policy: the "Restart required" instruction stayed on screen
 * after the level selector moved to another level, so the panel showed (and the copy
 * button copied) `NOVA_CAPTURE_LEVEL=forensic` under "allowlist for minimal". A failed
 * set also left the previous instruction beside the error. The instruction now names its
 * level and shows only while that level is selected.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const captureLevelSet = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    captureLevelGet: async () => ({
      current_level: 'standard',
      tiers: { minimal: ['a'], standard: ['a', 'b'], forensic: ['a', 'b', 'c'] },
      note: '',
    }),
    captureLevelSet: (...a: unknown[]) => captureLevelSet(...a),
    policyRecentDecisions: async () => ({ decision_ids: [] }),
    listAssets: async () => ({ assets: [] }),
    listRuns: async () => ({ runs: [] }),
  },
}));

import PolicyTab from '@/components/dashboard/tabs/PolicyTab';

const instruction = (level: string) =>
  `Set NOVA_CAPTURE_LEVEL=${level} in the server env and restart \`nova serve\`.`;

beforeEach(() => {
  captureLevelSet.mockReset();
  captureLevelSet.mockImplementation(async (level: string) => ({
    ok: true, level, instruction: instruction(level), note: 'Server-side state is not mutated.',
  }));
});

async function choose(level: string): Promise<void> {
  fireEvent.change(await screen.findByLabelText('Change capture level to'), { target: { value: level } });
}

describe('Capture Level Policy result follows the selected level', () => {
  it('names the level it was made for', async () => {
    render(<PolicyTab />);
    await choose('forensic');
    fireEvent.click(screen.getByRole('button', { name: 'Set' }));
    expect(await screen.findByText('Restart required for forensic')).toBeTruthy();
    expect(screen.getByText(instruction('forensic'))).toBeTruthy();
  });

  it('hides the instruction once another level is selected', async () => {
    render(<PolicyTab />);
    await choose('forensic');
    fireEvent.click(screen.getByRole('button', { name: 'Set' }));
    await screen.findByText(instruction('forensic'));
    await choose('minimal');
    expect(screen.queryByText(instruction('forensic'))).toBeNull();
    expect(screen.queryByText(/Restart required/)).toBeNull();
  });

  it('a failed set does not leave the previous instruction beside the error', async () => {
    render(<PolicyTab />);
    await choose('forensic');
    fireEvent.click(screen.getByRole('button', { name: 'Set' }));
    await screen.findByText(instruction('forensic'));

    captureLevelSet.mockRejectedValueOnce(new Error('503 Service Unavailable'));
    await choose('minimal');
    fireEvent.click(screen.getByRole('button', { name: 'Set' }));
    expect(await screen.findByText('Error: 503 Service Unavailable')).toBeTruthy();
    await choose('forensic');
    await waitFor(() => expect(screen.queryByText(instruction('forensic'))).toBeNull());
  });
});
