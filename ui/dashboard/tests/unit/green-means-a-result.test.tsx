/**
 * Green means that a check passed. A feature in a list, a lifecycle stage, a kind of support
 * and a count of nothing are not results, so none of them is drawn green.
 */
import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const getStats = vi.fn();
const listEvidence = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    getStats: (...a: unknown[]) => getStats(...a),
    listRuns: async () => ({ runs: [] }),
    listEvidence: (...a: unknown[]) => listEvidence(...a),
  },
  getConnection: () => ({ token: null, base: 'http://127.0.0.1:4321' }),
}));

import HomeTab from '@/components/dashboard/tabs/HomeTab';
import { BADGE_COLOR } from '@/components/dashboard/tabs/infra/badges';
import DockerRunnerCard from '@/components/dashboard/tabs/infra/DockerRunnerCard';
import { StatusBadge } from '@/components/dashboard/tabs/registry/lifecycle';

const stats = {
  run_count: 0, failed_run_count: 0, passed_run_count: 0, incomplete_run_count: 0,
  asset_count: 1, pending_eval_count: 0, production_asset_count: 1,
};

const count = (label: string) => screen.getByText(label).previousElementSibling!.className;

describe('green is kept for results', () => {
  beforeEach(() => {
    getStats.mockResolvedValue(stats);
    listEvidence.mockResolvedValue({ total: 0, count: 0, bundles: [] });
    vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('offline'); }));
  });
  afterEach(() => vi.unstubAllGlobals());

  it('does not draw a lifecycle stage as a passed check', () => {
    render(<StatusBadge status="production" />);
    expect(screen.getByText('production').className).not.toContain('status-success');
  });

  it('does not draw how much of a component the console shows as a result', () => {
    expect(BADGE_COLOR.ui).not.toContain('status-success');
  });

  it('lists features without a tick', () => {
    const { container } = render(<DockerRunnerCard />);
    expect(container.textContent).not.toContain('✓');
    expect(container.innerHTML).not.toContain('status-success');
  });

  it('does not colour a count of production assets or of nothing verified', async () => {
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => {
      expect(screen.getByText('evidence bundles').previousElementSibling!.textContent).toBe('0');
      expect(screen.getByText('production').previousElementSibling!.textContent).toBe('1');
    });
    for (const label of ['production', 'verified', 'recorded success']) {
      expect(count(label)).not.toContain('status-success');
    }
  });
});
