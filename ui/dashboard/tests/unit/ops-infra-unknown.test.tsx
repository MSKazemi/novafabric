/**
 * A status read that failed, is older than a server outage, or never happened reads unknown or
 * stale in the Operations and Infra tabs: never healthy, never empty.
 *
 * `@/lib/api` is NOT mocked: only `fetch` is stubbed.
 */
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import DashboardApp from '@/components/dashboard/DashboardApp';
import OpsTab from '@/components/dashboard/tabs/OpsTab';
import BackupCard from '@/components/dashboard/tabs/infra/BackupCard';
import CollectorCard from '@/components/dashboard/tabs/infra/CollectorCard';
import ObjectStoreCard from '@/components/dashboard/tabs/infra/ObjectStoreCard';
import { resetCapabilityStore } from '@/lib/featureGate';
import { resetServerVersionCache } from '@/lib/versionContract';

type Answer = () => Response | Promise<Response>;
const json = (body: unknown, status = 200): Answer => () => new Response(JSON.stringify(body), { status });
const fail: Answer = json({ detail: 'boom' }, 500);
const refuse: Answer = json({ detail: 'scope read required' }, 403);

const REPORT = { ok: true, checks: [{ name: 'capsule_dir', ok: true, detail: '/tmp/c' }] };
const COLLECTOR = { detected: true, stale: false, age_seconds: 1, collector_version: '9.9', spool_lag: 0 };
const BACKUPS = {
  detected: true, directory: '/b', count: 1,
  backups: [{ ok: true, filename: 'f.tar.gz', set_id: 'set-1', signing_status: 'signed' }],
};
const STATS = { configured: true, backend_type: 'local-wal', total_chunks: 7, total_size_bytes: 10 };
const CHAIN = { configured: true, entries: [{ hash: 'abc123', run_id: 'R1', timestamp: 't', size_bytes: 1 }] };

/** Current answer per path; a test swaps them. A path with none gets `otherwise`, or never answers. */
let routes: Record<string, Answer>;
let otherwise: Answer | null;
/** False: the server is gone, and every request fails. */
let alive: boolean;
let asked: string[];

beforeEach(() => {
  localStorage.setItem('novafabric.serve-token', 'tok');
  localStorage.setItem('novafabric.serve-base', 'http://127.0.0.1:4321');
  resetServerVersionCache();
  resetCapabilityStore();
  alive = true;
  asked = [];
  otherwise = null;
  routes = {
    '/api/version': json({ detail: 'no' }, 404),
    '/api/health': json({ ok: true }),
    '/api/doctor': json(REPORT),
    '/api/ops/daemon-status': json({ ok: true, alive: true }),
    '/api/infra/collector': json(COLLECTOR),
    '/api/infra/backups': json(BACKUPS),
    '/api/storage/stats': json(STATS),
    '/api/storage/manifest-chain': json(CHAIN),
  };
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const path = new URL(url).pathname;
    asked.push(path);
    if (!alive) throw new TypeError('Failed to fetch');
    return (routes[path] ?? otherwise)?.() ?? new Promise<Response>(() => {});
  }));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  localStorage.clear();
  window.history.replaceState({}, '', '/');
});

const text = () => document.body.textContent ?? '';
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });
const refresh = async () => {
  fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
  await flush();
};
const stale = () => screen.queryByTestId('data-state-stale');

describe('Operations tab', () => {
  it('reads an ok:false daemon answer as unknown, not as stopped', async () => {
    routes['/api/ops/daemon-status'] = json({ ok: false, alive: false, error: 'daemon status failed' });
    render(<OpsTab />);
    await screen.findByText('Status unknown');
    expect(screen.queryByText('Not running')).toBeNull();
  });

  it('shows nothing as healthy while the server is unreachable, and reads again when it is back', async () => {
    const view = render(<OpsTab serverReachable />);
    await screen.findByText('Running');
    expect(text()).toContain('1/1 ok');

    view.rerender(<OpsTab serverReachable={false} />);
    expect(screen.queryByText('Running')).toBeNull();
    expect(screen.getByText('Status unknown')).toBeInTheDocument();
    expect(stale()).toBeInTheDocument();
    expect(text()).not.toContain('1/1 ok');
    expect(text()).not.toContain('Diagnostics finished');
    expect(screen.getByText('✓').parentElement?.getAttribute('style')).not.toContain('success');
    expect(screen.getByText('was ok')).toBeInTheDocument();

    const before = asked.filter((p) => p === '/api/doctor').length;
    view.rerender(<OpsTab serverReachable />);
    await screen.findByText('Running');
    expect(asked.filter((p) => p === '/api/doctor').length).toBe(before + 1);
    expect(stale()).toBeNull();
  });
});

describe('Collector card', () => {
  it.each([
    ['fails', fail],
    ['is no longer served', json({ detail: 'no' }, 404)],
  ])('does not keep saying "Detected" after a check %s', async (_name, answer) => {
    render(<CollectorCard />);
    await screen.findByText('Detected');
    routes['/api/infra/collector'] = answer;
    await refresh();
    expect(screen.queryByText('Detected')).toBeNull();
    expect(stale()).toBeInTheDocument();
    expect(text()).toContain('Unknown — detected at the last successful check');
  });

  it('is stale while the server is unreachable, until a new check answers', async () => {
    const view = render(<CollectorCard serverReachable />);
    await screen.findByText('Detected');
    view.rerender(<CollectorCard serverReachable={false} />);
    expect(screen.queryByText('Detected')).toBeNull();
    expect(stale()).toBeInTheDocument();

    routes['/api/infra/collector'] = () => new Promise<Response>(() => {});
    view.rerender(<CollectorCard serverReachable />);
    await flush();
    expect(screen.queryByText('Detected')).toBeNull();
    expect(stale()).toBeInTheDocument();
  });

  it('does not let an older answer clear a newer failure', async () => {
    vi.useFakeTimers();
    const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    render(<CollectorCard />);
    await tick(10);
    let answerOlder!: (r: Response) => void;
    routes['/api/infra/collector'] = () => new Promise<Response>((r) => { answerOlder = r; });
    await tick(5000);
    routes['/api/infra/collector'] = fail;
    await tick(5000);
    answerOlder(new Response(JSON.stringify(COLLECTOR)));
    await tick(10);
    expect(stale()).toBeInTheDocument();
    expect(screen.queryByText('Detected')).toBeNull();
  });

  it('drops what it showed when the check is refused', async () => {
    render(<CollectorCard />);
    await screen.findByText('Detected');
    routes['/api/infra/collector'] = refuse;
    await refresh();
    expect(text()).not.toContain('9.9');
    expect(screen.getByRole('alert')).toHaveTextContent('scope read required');
  });
});

describe('Backup sets card', () => {
  const signed = () => screen.getByText('signed');

  it('marks an earlier listing stale after a failed read', async () => {
    render(<BackupCard />);
    await screen.findByText('set-1');
    expect(stale()).toBeNull();
    expect(signed().className).toContain('success');
    routes['/api/infra/backups'] = fail;
    await refresh();
    expect(stale()).toBeInTheDocument();
    expect(signed().className).not.toContain('success');
  });

  it('marks the listing stale while the server is unreachable', async () => {
    const view = render(<BackupCard serverReachable />);
    await screen.findByText('set-1');
    view.rerender(<BackupCard serverReachable={false} />);
    expect(stale()).toBeInTheDocument();
    expect(signed().className).not.toContain('success');
  });

  it('drops the listing when the read is refused', async () => {
    render(<BackupCard />);
    await screen.findByText('set-1');
    routes['/api/infra/backups'] = refuse;
    await refresh();
    expect(screen.queryByText('set-1')).toBeNull();
    expect(stale()).toBeNull();
  });
});

describe('Object store card', () => {
  it('is not labelled live once the shown figures are old', async () => {
    render(<ObjectStoreCard />);
    await screen.findByText('abc123');
    expect(screen.getByText('live')).toBeInTheDocument();
    routes['/api/storage/stats'] = fail;
    await refresh();
    expect(screen.queryByText('live')).toBeNull();
    expect(stale()).toBeInTheDocument();
  });

  it('is stale while the server is unreachable', async () => {
    const view = render(<ObjectStoreCard serverReachable />);
    await screen.findByText('abc123');
    view.rerender(<ObjectStoreCard serverReachable={false} />);
    expect(screen.queryByText('live')).toBeNull();
    expect(stale()).toBeInTheDocument();
  });

  it('drops the figures when the read is refused', async () => {
    render(<ObjectStoreCard />);
    await screen.findByText('abc123');
    routes['/api/storage/stats'] = refuse;
    await refresh();
    expect(screen.queryByText('abc123')).toBeNull();
    expect(screen.queryByText('local-wal')).toBeNull();
  });

  it.each([
    ['the chain could not be read', { configured: true, entries: [], error: 'could not read manifest chain' }, 'could not read manifest chain'],
    ['every entry was unreadable', { configured: true, entries: [], unreadable_entries: 2 }, '2 manifest entries could not be read'],
    ['the listing was cut', { configured: true, entries: [], truncated: true }, 'newer entries may be missing'],
    ['the server has no chain to read', { configured: false, available: false, entries: [], unavailable_reason: 'no store' }, 'not read here: no store'],
  ])('does not say there are no manifest entries when %s', async (_name, chain, said) => {
    routes['/api/storage/manifest-chain'] = json(chain);
    render(<ObjectStoreCard />);
    await flush();
    expect(text()).toContain(said);
    expect(text()).not.toContain('No manifest entries yet');
  });

  it('still says there are none when the server read an empty chain', async () => {
    routes['/api/storage/manifest-chain'] = json({ configured: true, entries: [] });
    render(<ObjectStoreCard />);
    await screen.findByText('No manifest entries yet.');
  });
});

describe('the dashboard tells the tabs that the server is gone', () => {
  it.each([
    ['ops', 'Running', 1],
    ['infra', 'Detected', 3],
  ])('on the %s tab', async (tab, healthy, marked) => {
    vi.useFakeTimers();
    const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    window.history.replaceState({}, '', `/?tab=${tab}`);
    // Connecting reads more than these tabs do.
    otherwise = json({ ok: true, version: '0.0.0' });
    routes['/api/health'] = otherwise;
    render(<DashboardApp />);
    await tick(500);
    // The tab's module is loaded lazily, which the fake timers do not drive.
    await act(async () => { await vi.dynamicImportSettled(); });
    await tick(500);
    expect(screen.getByText(healthy)).toBeInTheDocument();
    alive = false;
    await tick(30_000);
    expect(screen.getByText('server unreachable')).toBeInTheDocument();
    expect(screen.queryByText(healthy)).toBeNull();
    expect(screen.getAllByTestId('data-state-stale').length).toBeGreaterThanOrEqual(marked);
  });
});
