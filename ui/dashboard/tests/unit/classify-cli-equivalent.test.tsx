/**
 * The "CLI equivalent" of a dashboard classification must be a command the CLI
 * accepts: `nova classify from-capsule` takes no `--vocabulary`.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', () => ({
  api: {
    classifyFromCapsule: vi.fn(async () => ({
      result: {
        eu_ai_act_tier: 'minimal_risk',
        eu_ai_act_role: 'deployer',
        eu_ai_act_annex_iii_items: [],
        nist_rmf_impact: 'low',
        omb_flags: [],
        rationale: 'none',
        citations: [],
        vocabulary_version: 'eu-ai-act/2024.1.0',
      },
    })),
  },
}));

import ClassifyPanel from '@/components/dashboard/tabs/governance/ClassifyPanel';

describe('ClassifyPanel CLI equivalent', () => {
  it('copies a from-capsule command with no option the CLI lacks', async () => {
    render(<ClassifyPanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Capsule run ID'), { target: { value: 'run-1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Classify' }));
    const cmd = await screen.findByText(/^nova classify from-capsule/);
    expect(cmd.textContent).toBe('nova classify from-capsule <capsule_dir>');
    expect(screen.getByText(/nova classify run --input system\.yaml/)).toBeTruthy();
  });
});
