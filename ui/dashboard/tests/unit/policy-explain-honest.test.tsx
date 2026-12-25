/**
 * Policy tab → Policy Explain:
 * - a missing audit log comes back as HTTP 200, ok:false, no entries; the panel said
 *   "0 audit log entries for undefined" and "No entries found for this decision ID";
 * - the server bounds the search and sets `truncated` when it stopped before the oldest
 *   entry; the panel still said "No entries found" for history it never searched.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const policyExplain = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    policyExplain: (...a: unknown[]) => policyExplain(...a),
    policyRecentDecisions: async () => ({ decision_ids: [] }),
    captureLevelGet: () => new Promise(() => {}),
    listAssets: async () => ({ assets: [] }),
    listRuns: async () => ({ runs: [] }),
  },
}));

import PolicyTab from '@/components/dashboard/tabs/PolicyTab';

const ID = '0f8fad5b-d9cb-469f-a165-70867728950e';

beforeEach(() => {
  policyExplain.mockReset();
});

async function explain(): Promise<void> {
  render(<PolicyTab />);
  fireEvent.change(screen.getByLabelText('Decision ID'), { target: { value: ID } });
  fireEvent.click(screen.getByRole('button', { name: 'Explain' }));
  await waitFor(() => expect(policyExplain).toHaveBeenCalledWith(ID));
}

describe('Policy Explain failed and partial reads', () => {
  it('a missing audit log is a failure, not "No entries found"', async () => {
    policyExplain.mockResolvedValue({ ok: false, reason: 'audit log not found', entries: [], count: 0, next_cursor: null, truncated: false });
    await explain();
    expect(await screen.findByText('audit log not found')).toBeTruthy();
    expect(screen.queryByText('No entries found for this decision ID.')).toBeNull();
    expect(screen.queryByText(/audit log entr/)).toBeNull();
  });

  it('a search that stopped early does not say "No entries found"', async () => {
    policyExplain.mockResolvedValue({ ok: true, decision_id: ID, entries: [], count: 0, next_cursor: 512, truncated: true });
    await explain();
    expect(await screen.findByText(/Not found in the newest part of the audit log only/)).toBeTruthy();
    expect(screen.queryByText('No entries found for this decision ID.')).toBeNull();
  });

  it('matches from a search that stopped early say older entries were not searched', async () => {
    policyExplain.mockResolvedValue({ ok: true, decision_id: ID, entries: [{ audit_id: ID }], count: 1, next_cursor: 512, truncated: true });
    await explain();
    expect(await screen.findByText(/Shown from the newest part of the audit log only/)).toBeTruthy();
  });

  it('a whole-log search with no match still says "No entries found"', async () => {
    policyExplain.mockResolvedValue({ ok: true, decision_id: ID, entries: [], count: 0, next_cursor: null, truncated: false });
    await explain();
    expect(await screen.findByText('No entries found for this decision ID.')).toBeTruthy();
    expect(screen.queryByText(/newest part of the audit log/)).toBeNull();
  });
});

describe('Policy Explain says which log it reads', () => {
  it('names the dashboard log and says the command may show more', () => {
    render(<PolicyTab />);
    const section = screen.getByRole('heading', { name: 'Policy Explain' }).closest('section');
    expect(section?.textContent).toContain('Look up a decision by ID in the dashboard’s audit log');
    expect(section?.textContent).toContain(
      'nova policy explain <decision_id> reads the hash-chained audit log and may show more',
    );
  });
});
