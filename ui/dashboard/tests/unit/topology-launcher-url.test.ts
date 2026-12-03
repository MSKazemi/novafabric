/**
 * #278 — the Topology button puts no token in the URL when the viewer is served on
 * this dashboard's own origin (the bundled `nova serve` case): the viewer reads the
 * dashboard's stored connection under the same keys. Another origin cannot read that
 * storage, so it still gets the one-time `?token=` hand-off.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { BASE_KEY, TOKEN_KEY, setConnection } from '@/lib/api';
import { openTopologyWindow, topologyUrl } from '@/components/dashboard/TopologyLauncher';

const PAGE = 'http://127.0.0.1:4321';

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('topologyUrl', () => {
  it('same origin: /topology/ with no token in the URL', () => {
    expect(topologyUrl({ token: 'tok', base: PAGE }, PAGE)).toBe(`${PAGE}/topology/`);
    expect(topologyUrl({ token: 'tok', base: `${PAGE}/` }, PAGE)).toBe(`${PAGE}/topology/`);
    expect(topologyUrl({ token: 'tok', base: '' }, PAGE)).toBe(`${PAGE}/topology/`);
  });

  it('another origin: the one-time ?token= hand-off, URL-encoded', () => {
    expect(topologyUrl({ token: 'a b', base: 'http://127.0.0.1:8080' }, PAGE)).toBe(
      'http://127.0.0.1:8080/topology/?token=a%20b',
    );
    // localhost and 127.0.0.1 are different origins with separate storage.
    expect(topologyUrl({ token: 't', base: 'http://localhost:4321' }, PAGE)).toBe(
      'http://localhost:4321/topology/?token=t',
    );
  });

  it('no token: no query at all', () => {
    expect(topologyUrl({ token: null, base: 'http://127.0.0.1:8080' }, PAGE)).toBe('http://127.0.0.1:8080/topology/');
  });
});

describe('openTopologyWindow', () => {
  it('opens the same-origin viewer without the token', () => {
    setConnection('s3cr3t', window.location.origin);
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    openTopologyWindow();
    expect(open).toHaveBeenCalledTimes(1);
    const url = open.mock.calls[0]![0] as string;
    expect(url).toBe(`${window.location.origin}/topology/`);
    expect(url).not.toContain('s3cr3t');
    expect(open.mock.calls[0]![2]).toBe('noopener,noreferrer');
  });
});

describe('the storage keys are shared with the topology viewer', () => {
  // packages/nova-dashboard reads these keys to find the token without a URL hand-off;
  // a rename on either side would send every same-origin viewer to its error screen.
  const viewer = readFileSync(
    join(__dirname, '..', '..', '..', '..', 'packages', 'nova-dashboard', 'src', 'auth', 'serveToken.ts'),
    'utf8',
  );

  it('pins the keys', () => {
    expect(TOKEN_KEY).toBe('novafabric.serve-token');
    expect(BASE_KEY).toBe('novafabric.serve-base');
  });

  it('matches what the viewer declares', () => {
    expect(viewer).toContain(`DASHBOARD_TOKEN_KEY = "${TOKEN_KEY}";`);
    expect(viewer).toContain(`DASHBOARD_BASE_KEY = "${BASE_KEY}";`);
  });
});
