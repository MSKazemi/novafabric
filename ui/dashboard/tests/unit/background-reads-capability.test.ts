/**
 * Reads nobody clicked for (a sidebar badge, a suggestion list, a palette source) ask the
 * capability list first: a server that says it lacks the route is not called, and what it
 * lacks is not reported as a failed read. A server that cannot say is still asked.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const serverVersion = vi.fn();
const listAssets = vi.fn();
const incidentList = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    serverVersion: () => serverVersion(),
    searchRuns: async () => ({ items: [{ run_id: 'plan-run' }] }),
    listAssets: () => listAssets(),
    incidentList: () => incidentList(),
  },
  getConnection: () => ({ token: '', base: 'http://nova.test' }),
}));

import { createPaletteSearch } from '@/components/dashboard/commands/paletteSearch';
import { mayRead, resetCapabilityStore } from '@/lib/featureGate';
import { CAPABILITY_LABELS, DASHBOARD_API_CONTRACT, resetServerVersionCache } from '@/lib/versionContract';

const serverWithout = (...missing: string[]) => ({
  service: 'nova-serve',
  version: '0.110.0',
  build_sha: 'unknown',
  api_contract: DASHBOARD_API_CONTRACT,
  capabilities: Object.keys(CAPABILITY_LABELS).filter((c) => !missing.includes(c)),
  flag_dependent: ['topology', 'topology_live'],
});

beforeEach(() => {
  resetServerVersionCache();
  resetCapabilityStore();
  serverVersion.mockReset();
  listAssets.mockReset().mockResolvedValue({ assets: [{ id: 'a1', name: 'planner', version: '1' }] });
  incidentList.mockReset().mockResolvedValue({ incidents: [{ id: 'i1', title: 'plan leak' }] });
});

describe('mayRead', () => {
  it('waits for the first answer, then says what the server says', async () => {
    let answer: (v: unknown) => void = () => {};
    serverVersion.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    const settled = vi.fn();
    const holds = mayRead('holds').then((v) => { settled(); return v; });
    const incidents = mayRead('incidents');
    await Promise.resolve();
    expect(settled).not.toHaveBeenCalled();
    answer(serverWithout('holds'));
    expect(await holds).toBe(false);
    expect(await incidents).toBe(true);
    // Known now: no second read.
    expect(await mayRead('holds')).toBe(false);
    expect(serverVersion).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['a server without the version route', { status: 404 }],
    ['a failed read', new Error('offline')],
  ])('%s is still asked', async (_name, error) => {
    serverVersion.mockRejectedValue(error);
    expect(await mayRead('holds')).toBe(true);
  });

  it('a version read that never answers holds the caller for a bounded time only', async () => {
    vi.useFakeTimers();
    try {
      serverVersion.mockReturnValue(new Promise(() => {}));
      const asked = mayRead('holds');
      await vi.advanceTimersByTimeAsync(3_000);
      expect(await asked).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('the palette search', () => {
  const search = () => createPaletteSearch(vi.fn(), vi.fn())('plan').then((c) => c.map((x) => x.id));

  it('leaves out what the server does not serve, without calling the search failed', async () => {
    serverVersion.mockResolvedValue(serverWithout('registry', 'incidents'));
    expect(await search()).toEqual(['ent:run:plan-run']);
    expect(listAssets).not.toHaveBeenCalled();
    expect(incidentList).not.toHaveBeenCalled();
  });

  it('reads both on a server that serves them', async () => {
    serverVersion.mockResolvedValue(serverWithout());
    expect(await search()).toEqual(['ent:run:plan-run', 'ent:asset:a1', 'ent:incident:i1']);
  });
});
