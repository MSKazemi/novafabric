/**
 * The server marks an answer read from a run whose seal does not verify. A view that
 * drops the mark shows the values as evidence.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const BROKEN = { seal_status: 'digest_mismatch', seal_reason: 'capsule.yaml' };
const NOTICE = 'Files of this run changed after it was sealed.';

const TIER = {
  eu_ai_act_tier: 'minimal_risk',
  eu_ai_act_role: 'deployer',
  eu_ai_act_annex_iii_items: [],
  nist_rmf_impact: 'low',
  omb_flags: [],
  rationale: 'none',
  citations: [],
  vocabulary_version: 'eu-ai-act/2024.1.0',
};

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    classifyFromCapsule: vi.fn(async () => ({ result: TIER, ...BROKEN })),
  },
}));

import ClassifyPanel from '@/components/dashboard/tabs/governance/ClassifyPanel';
import ForensicsTimelinePanel from '@/components/capsule/ForensicsTimelinePanel';

describe('a read over a broken seal says so', () => {
  it('beside the risk tier', async () => {
    render(<ClassifyPanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Capsule run ID'), { target: { value: 'run-1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Classify' }));
    expect(await screen.findByText(NOTICE)).toBeTruthy();
    // The warning is about the run that was asked about, not the one typed since.
    fireEvent.change(screen.getByLabelText('Capsule run ID'), { target: { value: 'run-2' } });
    expect(screen.queryByText(NOTICE)).toBeNull();
  });

  it('above the forensics timeline, and only then', () => {
    const timeline = { incident_id: 'run-1', events: [], gaps: [], honesty_line: 'h' };
    const { rerender } = render(<ForensicsTimelinePanel data={timeline} loading={false} error={null} />);
    expect(screen.queryByText(NOTICE)).toBeNull();
    rerender(<ForensicsTimelinePanel data={{ ...timeline, ...BROKEN }} loading={false} error={null} />);
    expect(screen.getByText(NOTICE)).toBeTruthy();
  });
});
