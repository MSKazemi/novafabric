/**
 * A rejected proposal, or one whose stored approval cannot be read, is not
 * waiting for an approval, so the card must not say that it is.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const sealListProposals = vi.fn();

vi.mock('@/lib/api', () => ({
  api: { sealListProposals: (...a: unknown[]) => sealListProposals(...a) },
}));

import ProposalsPanel from '@/components/dashboard/tabs/seal/ProposalsPanel';

const LABELS = ['Approved', 'Rejected', 'Unreadable approval', 'Awaiting approval'];

describe('ProposalsPanel decision', () => {
  it.each([
    ['approved', true, 'Approved'],
    ['rejected', false, 'Rejected'],
    ['unreadable', false, 'Unreadable approval'],
    [null, false, 'Awaiting approval'],
    // A server that predates the field.
    [undefined, true, 'Approved'],
    [undefined, false, 'Awaiting approval'],
  ])('decision %s with has_approval %s shows "%s"', async (decision, hasApproval, label) => {
    sealListProposals.mockResolvedValue([
      {
        uuid: '00000000-0000-0000-0000-000000000001',
        capsule_id: 'run-1',
        proposer_subject: 'alice',
        justification: '',
        timestamp: '2026-12-01T10:00:00Z',
        policy_version: '1',
        has_approval: hasApproval,
        approver_subject: null,
        approval_timestamp: null,
        decision,
      },
    ]);
    render(<ProposalsPanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Capsule ID'), { target: { value: 'run-1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Load proposals' }));

    expect(await screen.findByText(label)).toBeTruthy();
    for (const other of LABELS.filter((l) => l !== label)) {
      expect(screen.queryByText(other)).toBeNull();
    }
    const verify = screen.getByRole('button', { name: 'Verify SoD chain' }) as HTMLButtonElement;
    expect(verify.disabled).toBe(!hasApproval);
  });

  it('a failed read is not "no proposals" for the capsule read before it', async () => {
    sealListProposals.mockResolvedValueOnce([]).mockRejectedValueOnce(new Error('scope read required'));
    render(<ProposalsPanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Capsule ID'), { target: { value: 'run-1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Load proposals' }));
    expect(await screen.findByText(/No proposals found for capsule "run-1"/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Load proposals' }));
    expect(await screen.findByText(/scope read required/)).toBeTruthy();
    expect(screen.queryByText(/No proposals found/)).toBeNull();
  });
});
