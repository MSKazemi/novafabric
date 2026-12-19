/**
 * #278 — the Topology button never puts the token in a URL. Served on this dashboard's
 * own origin (the bundled `nova serve` case) the viewer reads the dashboard's stored
 * connection; on another origin it asks this tab for the token by message.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { BASE_KEY, TOKEN_KEY, setConnection } from '@/lib/api';
import { cookieSession } from '@/lib/bearer';
import {
  TOPOLOGY_READY,
  TOPOLOGY_TOKEN,
  openTopologyWindow,
  topologyUrl,
} from '@/components/dashboard/TopologyLauncher';

const PAGE = 'http://127.0.0.1:4321';
const OTHER = 'http://127.0.0.1:8080';

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.runOnlyPendingTimers(); // ends any hand-off still listening
  vi.useRealTimers();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('topologyUrl', () => {
  it('is /topology/ on the server, with no token', () => {
    expect(topologyUrl(PAGE, PAGE)).toBe(`${PAGE}/topology/`);
    expect(topologyUrl(`${PAGE}/`, PAGE)).toBe(`${PAGE}/topology/`);
    expect(topologyUrl('', PAGE)).toBe(`${PAGE}/topology/`);
    expect(topologyUrl(OTHER, PAGE)).toBe(`${OTHER}/topology/`);
  });
});

/** A stand-in for the opened tab. */
function viewerTab() {
  return { postMessage: vi.fn() } as unknown as Window & { postMessage: ReturnType<typeof vi.fn> };
}

function say(source: Window, origin: string, data: unknown) {
  window.dispatchEvent(new MessageEvent('message', { source, origin, data }));
}

describe('openTopologyWindow', () => {
  it('a token held in memory on this origin is handed over, as nothing stored holds it', () => {
    setConnection('s3cr3t', window.location.origin);
    const viewer = viewerTab();
    vi.spyOn(window, 'open').mockReturnValue(viewer);
    openTopologyWindow();
    say(viewer, window.location.origin, { type: TOPOLOGY_READY });
    expect(viewer.postMessage.mock.calls).toEqual([
      [{ type: TOPOLOGY_TOKEN, token: 's3cr3t' }, window.location.origin],
    ]);
  });

  it('a cookie session on the same origin: no token anywhere, and no link back', () => {
    setConnection(cookieSession('page-key'), window.location.origin);
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    openTopologyWindow();
    expect(open).toHaveBeenCalledTimes(1);
    expect(open.mock.calls[0]).toEqual([`${window.location.origin}/topology/`, '_blank', 'noopener,noreferrer']);
  });

  it('another origin: opens without the token and answers every time the viewer asks', () => {
    setConnection('s3cr3t', OTHER);
    const viewer = viewerTab();
    const open = vi.spyOn(window, 'open').mockReturnValue(viewer);
    openTopologyWindow();
    expect(open.mock.calls[0]).toEqual([`${OTHER}/topology/`, '_blank']);
    expect(viewer.postMessage).not.toHaveBeenCalled();

    say(viewer, OTHER, { type: TOPOLOGY_READY });
    vi.advanceTimersByTime(10 * 60_000); // a reload much later
    say(viewer, OTHER, { type: TOPOLOGY_READY });

    const answer = [{ type: TOPOLOGY_TOKEN, token: 's3cr3t' }, OTHER];
    expect(viewer.postMessage.mock.calls).toEqual([answer, answer]);
  });

  it('answers from the connection as it is now, and not for another server', () => {
    setConnection('s3cr3t', OTHER);
    const viewer = viewerTab();
    vi.spyOn(window, 'open').mockReturnValue(viewer);
    openTopologyWindow();

    setConnection('rotated', OTHER);
    say(viewer, OTHER, { type: TOPOLOGY_READY });
    setConnection('elsewhere', 'http://127.0.0.1:9000');
    say(viewer, OTHER, { type: TOPOLOGY_READY });
    localStorage.clear(); // disconnected
    say(viewer, OTHER, { type: TOPOLOGY_READY });

    expect(viewer.postMessage.mock.calls).toEqual([[{ type: TOPOLOGY_TOKEN, token: 'rotated' }, OTHER]]);
  });

  it('answers nobody else: another window, another origin, another message', () => {
    setConnection('s3cr3t', OTHER);
    const viewer = viewerTab();
    const stranger = viewerTab();
    vi.spyOn(window, 'open').mockReturnValue(viewer);
    openTopologyWindow();

    say(stranger, OTHER, { type: TOPOLOGY_READY });
    say(viewer, 'http://evil.example', { type: TOPOLOGY_READY });
    say(viewer, OTHER, { type: 'something-else' });
    say(viewer, OTHER, null);

    expect(viewer.postMessage).not.toHaveBeenCalled();
    expect(stranger.postMessage).not.toHaveBeenCalled();
  });

  it('says so when the viewer never asks', () => {
    setConnection('s3cr3t', OTHER);
    vi.spyOn(window, 'open').mockReturnValue(viewerTab());
    const onQuiet = vi.fn();
    openTopologyWindow(onQuiet);

    vi.advanceTimersByTime(15_000);
    expect(onQuiet).toHaveBeenCalledWith(OTHER);
  });

  it('a viewer that asked, or was closed, is not reported as quiet', () => {
    setConnection('s3cr3t', OTHER);
    const asked = viewerTab();
    const closed = viewerTab() as unknown as { closed: boolean };
    const open = vi.spyOn(window, 'open').mockReturnValueOnce(asked).mockReturnValueOnce(closed as unknown as Window);
    const onQuiet = vi.fn();
    openTopologyWindow(onQuiet);
    openTopologyWindow(onQuiet);
    say(asked, OTHER, { type: TOPOLOGY_READY });
    closed.closed = true;
    vi.advanceTimersByTime(60_000);
    expect(open).toHaveBeenCalledTimes(2);
    expect(onQuiet).not.toHaveBeenCalled();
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

  it('matches the hand-off messages the viewer declares', () => {
    expect(viewer).toContain(`TOPOLOGY_READY = "${TOPOLOGY_READY}";`);
    expect(viewer).toContain(`TOPOLOGY_TOKEN = "${TOPOLOGY_TOKEN}";`);
  });

  it('matches what the viewer declares', () => {
    expect(viewer).toContain(`DASHBOARD_TOKEN_KEY = "${TOKEN_KEY}";`);
    expect(viewer).toContain(`DASHBOARD_BASE_KEY = "${BASE_KEY}";`);
  });
});
