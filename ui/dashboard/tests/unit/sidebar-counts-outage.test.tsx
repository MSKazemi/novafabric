/**
 * A sidebar count read before a server outage is not shown while the server is unreachable:
 * a count that is not known is not shown. The counts are read again when the server is back,
 * unless it no longer knows this sign-in: then a badge read must not be what ends it.
 */
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import DashboardApp from '@/components/dashboard/DashboardApp';
import { resetCapabilityStore } from '@/lib/featureGate';
import { resetServerVersionCache } from '@/lib/versionContract';

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const incident = (id: string) => ({
  id, title: id, status: 'open', severity: 'high', classification: 'privacy',
  occurred_at: '2026-12-01T10:00:00+00:00', run_ids: [], deadlines: [],
});

let alive: boolean;
/** A restarted server: up again, and every credential from before is refused. */
let restarted: boolean;
/** An older server: it has no `/api/version` route. */
let noVersionRoute: boolean;
let asked: string[];
let open: ReturnType<typeof incident>[];
/** The server holds more incidents than it lists. */
let capped: boolean;

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
  localStorage.setItem('novafabric.serve-token', 'tok');
  localStorage.setItem('novafabric.serve-base', 'http://127.0.0.1:4321');
  // The five-area layout: its Incidents row draws the number (the classic one draws a tag there).
  localStorage.setItem('novafabric.layout', 'areas');
  resetServerVersionCache();
  resetCapabilityStore();
  alive = true;
  restarted = false;
  capped = false;
  noVersionRoute = false;
  asked = [];
  open = [incident('inc-1'), incident('inc-2')];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (!alive) throw new TypeError('Failed to fetch');
    const path = new URL(url).pathname;
    asked.push(path);
    if (restarted && path !== '/api/health') return json({ detail: 'missing or invalid token' }, 401);
    if (noVersionRoute && path === '/api/version') return json({ detail: 'Not Found' }, 404);
    if (path === '/api/incidents') return json({ ok: true, incidents: open, total: capped ? 900 : open.length, truncated: capped });
    return json({ ok: true, version: '0.0.0' });
  }));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  localStorage.clear();
  window.history.replaceState({}, '', '/');
});

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const navRow = () => screen.getByTitle(/^Incidents — press/);

describe('sidebar counts during an outage', () => {
  it('drops the open-incident number while the server is unreachable, and reads it again after', async () => {
    render(<DashboardApp />);
    await advance(100);
    fireEvent.click(screen.getByRole('button', { name: 'Operations' }));
    expect(navRow()).toHaveTextContent('2');

    alive = false;
    await advance(15_000);
    expect(screen.getByText('server unreachable')).toBeInTheDocument();
    expect(navRow().textContent).not.toMatch(/\d/);

    alive = true;
    open = [incident('inc-1')];
    await advance(120_000);
    expect(screen.getByText('connected')).toBeInTheDocument();
    expect(navRow()).toHaveTextContent('1');
  });

  it('reads the number again from a server that has no version route', async () => {
    noVersionRoute = true;
    render(<DashboardApp />);
    await advance(100);
    fireEvent.click(screen.getByRole('button', { name: 'Operations' }));

    alive = false;
    await advance(15_000);
    alive = true;
    await advance(120_000);

    expect(navRow()).toHaveTextContent('2');
  });

  it('leaves a sign-in the restarted server no longer knows to the next read of the view', async () => {
    render(<DashboardApp />);
    await advance(100);
    fireEvent.click(screen.getByRole('button', { name: 'Operations' }));

    alive = false;
    await advance(15_000);
    alive = true;
    restarted = true;
    asked = [];
    await advance(120_000);

    // The session probe is all that is asked for the sidebar; Home's own reads are not at issue.
    expect(asked).toContain('/api/version');
    expect(asked).not.toContain('/api/incidents');
    expect(asked).not.toContain('/api/holds');
    expect(navRow().textContent).not.toMatch(/\d/);
  });
});

describe('the open-incident number of a capped list', () => {
  it('reads as at least that many, not as the number of open incidents', async () => {
    capped = true;
    render(<DashboardApp />);
    await advance(100);
    fireEvent.click(screen.getByRole('button', { name: 'Operations' }));
    expect(navRow()).toHaveTextContent('2+');
  });
});
