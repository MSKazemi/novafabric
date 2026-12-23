/**
 * A panel that reads another capability's route (the Runs aggregate strip, the
 * Home evidence counts) says when the server does not serve it, and does not
 * call it.
 */
import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const serverVersion = vi.fn();
const analyticsSummary = vi.fn(async () => ({ buckets: [] }));
const listEvidence = vi.fn(async () => ({ count: 0, total: 0, bundles: [] }));

vi.mock('@/lib/api', () => ({
  api: {
    serverVersion: () => serverVersion(),
    analyticsSummary: () => analyticsSummary(),
    listEvidence: () => listEvidence(),
    getStats: () => new Promise(() => {}),
    listRuns: () => new Promise(() => {}),
  },
  getConnection: () => ({ token: '', base: 'http://nova.test' }),
}));

import { CAPABILITY_LABELS, DASHBOARD_API_CONTRACT, resetServerVersionCache } from '@/lib/versionContract';
import { resetCapabilityStore } from '@/lib/featureGate';
import AggregateStrip from '@/components/dashboard/tabs/runs/AggregateStrip';
import HomeTab from '@/components/dashboard/tabs/HomeTab';

const serves = (...missing: string[]) =>
  serverVersion.mockResolvedValue({
    service: 'nova-serve',
    version: '0.110.0',
    build_sha: 'unknown',
    api_contract: DASHBOARD_API_CONTRACT,
    capabilities: Object.keys(CAPABILITY_LABELS).filter((c) => !missing.includes(c)),
    flag_dependent: ['topology', 'topology_live'],
  });

const strip = <AggregateStrip since="" until="" filterText="" statusFilter="all" search="" refreshTick={0} />;

beforeEach(() => {
  resetServerVersionCache();
  resetCapabilityStore();
  serverVersion.mockReset();
  analyticsSummary.mockClear();
  listEvidence.mockClear();
});

describe('Runs aggregate strip', () => {
  it('says the server does not serve analytics, naming its version, without calling it', async () => {
    serves('analytics');
    render(strip);
    const state = await screen.findByTestId('feature-unavailable');
    expect(state).toHaveTextContent('Run aggregates');
    expect(state).toHaveTextContent('novafabric 0.110.0 does not serve this view');
    expect(analyticsSummary).not.toHaveBeenCalled();
  });

  it('reads the aggregate when the server serves it', async () => {
    serves();
    render(strip);
    await waitFor(() => expect(analyticsSummary).toHaveBeenCalled());
    expect(screen.queryByTestId('feature-unavailable')).toBeNull();
  });
});

describe('Home evidence counts', () => {
  it('says the server does not serve evidence instead of showing a silent dash', async () => {
    serves('evidence');
    render(<HomeTab onNavigate={() => {}} />);
    const state = await screen.findByTestId('feature-unavailable');
    expect(state).toHaveTextContent('Evidence bundle counts');
    expect(state).toHaveTextContent('novafabric 0.110.0 does not serve this view');
    expect(listEvidence).not.toHaveBeenCalled();
  });

  it('reads the counts when the server serves evidence', async () => {
    serves();
    render(<HomeTab onNavigate={() => {}} />);
    await waitFor(() => expect(listEvidence).toHaveBeenCalled());
    expect(screen.queryByTestId('feature-unavailable')).toBeNull();
  });
});
