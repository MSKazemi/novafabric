/**
 * The policy engine fails closed: it answers `allow: false` when it evaluated nothing.
 * The check view called that a DENY, as if a policy had judged the action.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const checkPolicy = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    checkPolicy: (...a: unknown[]) => checkPolicy(...a),
    policyRecentDecisions: async () => ({ decision_ids: [] }),
    captureLevelGet: () => new Promise(() => {}),
    listAssets: async () => ({ assets: [] }),
    listRuns: async () => ({ runs: [] }),
  },
}));

import PolicyTab from '@/components/dashboard/tabs/PolicyTab';

beforeEach(() => {
  checkPolicy.mockReset();
});

async function check(reason: string): Promise<void> {
  checkPolicy.mockResolvedValue({ allow: false, reason, decision_id: 'd', policy_path: 'p' });
  render(<PolicyTab />);
  fireEvent.click(screen.getByRole('button', { name: /run policy check/i }));
  await screen.findByText(reason);
}

describe('Policy check verdict', () => {
  it.each([
    "no policy registered for action 'promote'",
    'opa eval timed out after 10s',
    'opa eval error: rego_parse_error',
  ])('says nothing was evaluated: %s', async (reason) => {
    await check(reason);
    expect(screen.getByText('NOT EVALUATED')).toBeTruthy();
    expect(screen.queryByText('DENY')).toBeNull();
  });

  it('drops the verdict when the form it was asked from changes', async () => {
    await check('eval score below threshold');
    fireEvent.change(screen.getByLabelText('Subject roles (comma-separated)'), { target: { value: 'admin' } });
    expect(screen.queryByText('DENY')).toBeNull();
    expect(screen.queryByText('eval score below threshold')).toBeNull();
  });

  it("a policy's own refusal is still a DENY", async () => {
    await check('eval score below threshold');
    expect(screen.getByText('DENY')).toBeTruthy();
    expect(screen.queryByText('NOT EVALUATED')).toBeNull();
  });
});
