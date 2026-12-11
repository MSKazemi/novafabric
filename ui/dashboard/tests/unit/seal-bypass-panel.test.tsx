/**
 * Under a separation-of-duties bypass the five checks do not run, so the panel
 * must say a bypass was used and never report the verification as passed.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const sealVerify = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    sealListProposals: vi.fn(async () => [
      {
        uuid: '00000000-0000-0000-0000-000000000001',
        proposer_subject: 'alice',
        timestamp: '2026-12-01T10:00:00Z',
        has_approval: true,
        approver_subject: 'bob',
        approval_timestamp: '2026-12-01T11:00:00Z',
        policy_version: 1,
      },
    ]),
    sealVerify: (...a: unknown[]) => sealVerify(...a),
  },
}));

import ProposalsPanel from '@/components/dashboard/tabs/seal/ProposalsPanel';

async function verify() {
  render(<ProposalsPanel runIds={[]} />);
  fireEvent.change(screen.getByLabelText('Capsule ID'), { target: { value: 'run-1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Load proposals' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Verify SoD chain' }));
}

const base = { capsule_id: 'run-1', passed: true, exit_code: 0 };

describe('ProposalsPanel verification headline', () => {
  beforeEach(() => sealVerify.mockReset());

  it('says a bypass was used, with the server message, and never "passed"', async () => {
    sealVerify.mockResolvedValue({
      ...base,
      bypass_used: true,
      message: 'bypass active until 2026-12-12T00:00:00+00:00 — reason: hotfix',
      check_results: [],
    });
    await verify();
    expect(await screen.findByText(/SoD bypass used/)).toBeTruthy();
    expect(screen.getByText(/reason: hotfix/)).toBeTruthy();
    expect(screen.queryByText(/verification passed/i)).toBeNull();
  });

  it('keeps "passed" for a verification that ran its checks', async () => {
    sealVerify.mockResolvedValue({
      ...base,
      bypass_used: false,
      message: 'SoD verification passed',
      check_results: [{ check: 1, name: 'proposal', passed: true, message: 'ok' }],
    });
    await verify();
    expect(await screen.findByText(/SoD verification passed/)).toBeTruthy();
    expect(screen.queryByText(/bypass/i)).toBeNull();
  });
});
