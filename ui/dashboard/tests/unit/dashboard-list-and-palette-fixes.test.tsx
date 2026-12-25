/**
 * "Load more" for runs that arrive by the stream, palette entries that select
 * what was chosen, the Operations tab's Refresh, and the Runs search debounce.
 */
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { createPaletteSearch } from '@/components/dashboard/commands/paletteSearch';
import IncidentsTab from '@/components/dashboard/tabs/IncidentsTab';
import OpsTab from '@/components/dashboard/tabs/OpsTab';
import RegistryTab from '@/components/dashboard/tabs/RegistryTab';
import RunFilters, { type RunFiltersProps } from '@/components/dashboard/tabs/runs/RunFilters';
import { LIVE_QUERY_SYNC_MS, useRunSearch } from '@/components/dashboard/tabs/runs/useRunSearch';
import { api, SERVE_DEADLINE_MS, setConnection } from '@/lib/api';
import { useUrlState } from '@/lib/useUrlState';
import { settle } from './settle';

let pushRun: () => void = () => {};

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  openManagedRunStream: (onRun: (r: unknown) => void) => {
    pushRun = () => onRun({ run_id: 'new' });
    return { close: () => {} };
  },
}));
vi.mock('@/components/dashboard/tabs/runs/RunsSavedViewsBar', () => ({ default: () => null }));

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
type Answer = (url: URL, init?: RequestInit) => Response | Promise<Response>;
const never = () => new Promise<Response>(() => {});

function serve(answers: Record<string, Answer>) {
  vi.stubGlobal('fetch', vi.fn(async (raw: string, init?: RequestInit) => {
    const url = new URL(raw);
    return (answers[url.pathname] ?? never)(url, init);
  }));
}

beforeEach(() => {
  vi.stubGlobal('IntersectionObserver', class { observe() {} unobserve() {} disconnect() {} });
  setConnection('tok', 'http://127.0.0.1:4321');
  // Virtualized tables render no row in a 0 px jsdom scroller.
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
  window.history.replaceState({}, '', '/');
});

describe('a filtered list that was empty', () => {
  it('offers the next page when more new runs match than one page holds', async () => {
    let calls = 0;
    serve({
      '/api/runs/search': () => json(calls++ === 0
        ? { items: [], next_cursor: null, total_approx: 0 }
        : { items: [{ run_id: 'f9' }], next_cursor: 'c1', total_approx: 80 }),
    });
    vi.useFakeTimers();
    const { result } = renderHook(() => useRunSearch({
      search: 'f', statusFilter: 'all', since: '', until: '', refreshTick: 0,
    }));
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(result.current.hasMore).toBe(false);
    act(() => pushRun());
    await act(async () => { await vi.advanceTimersByTimeAsync(LIVE_QUERY_SYNC_MS); });
    expect(result.current.hasMore).toBe(true);
  });
});

describe('a palette entry', () => {
  it('passes the chosen asset and incident id', async () => {
    vi.spyOn(api, 'searchRuns').mockResolvedValue({ items: [] } as never);
    vi.spyOn(api, 'listAssets').mockResolvedValue({ assets: [{ id: 'a 1', name: 'plan', version: '1' }] } as never);
    vi.spyOn(api, 'incidentList').mockResolvedValue({ incidents: [{ id: 'i1', title: 'plan leak' }] } as never);
    const open = vi.fn();
    for (const command of await createPaletteSearch(vi.fn(), open)('plan')) command.run();
    expect(open.mock.calls).toEqual([['registry', 'a 1'], ['incidents', 'i1']]);
  });

  const asset = (i: number) => ({
    id: `id-${i}`, name: `asset-${i}`, version: '1', asset_type: 'agent', status: 'development',
    eval_results_total: 0,
  });
  const registry: Record<string, Answer> = {
    '/api/assets': (url) => {
      const first = url.searchParams.get('offset') === '0';
      return json({ assets: first ? [asset(1), asset(2)] : [asset(3)], total: 3, has_more: first });
    },
    '/api/assets/id-1': () => json({ id: 'id-1', spec_json: '{"description":"first asset"}' }),
    '/api/assets/id-3': () => json({ id: 'id-3', spec_json: '{"description":"third asset"}' }),
    '/api/registry/suggestions': () => json({ suggestions: [] }),
  };

  it('selects the asset in the Registry, loading further pages to reach it', async () => {
    window.history.replaceState({}, '', '/?tab=registry&asset=id-3');
    serve(registry);
    render(<RegistryTab onFlash={() => {}} refreshTick={0} />);
    await settle();
    expect(screen.getByText('third asset')).toBeTruthy();
    expect(window.location.search).toBe('?tab=registry');
  });

  it('says so when the chosen asset is not listed', async () => {
    window.history.replaceState({}, '', '/?tab=registry&asset=gone');
    serve(registry);
    const flash = vi.fn();
    render(<RegistryTab onFlash={flash} refreshTick={0} />);
    await settle();
    expect(flash).toHaveBeenCalledWith('error', expect.stringContaining('gone'));
  });

  const incident = (id: string, title: string) => ({
    id, title, classification: 'privacy', severity: 'high', status: 'closed',
    occurred_at: '2026-12-01T10:00:00+00:00', aware_at: null, run_ids: [], deadlines: [],
  });

  it('opens the chosen incident', async () => {
    window.history.replaceState({}, '', '/?tab=incidents&incident=i2');
    serve({ '/api/incidents': () => json({ ok: true, incidents: [incident('i1', 'one'), incident('i2', 'two')] }) });
    vi.spyOn(api, 'incidentList').mockResolvedValue({
      ok: true, incidents: [incident('i1', 'one'), incident('i2', 'two')],
    } as never);
    render(<IncidentsTab />);
    expect(await screen.findByRole('dialog', { name: 'Triage — two' })).toBeTruthy();
    expect(window.location.search).toBe('?tab=incidents');
  });

  it('is wired to the URL by the app', async () => {
    const { readFileSync } = await import('node:fs');
    const { join } = await import('node:path');
    const app = readFileSync(join(__dirname, '../../src/components/dashboard/DashboardApp.tsx'), 'utf8');
    expect(app).toMatch(/createPaletteSearch\(handleOpenRun, handleOpenEntity\)/);
    expect(app).toMatch(/p\.delete\('asset'\);\s*p\.delete\('incident'\);/);
  });
});

describe('the Operations tab', () => {
  const report = (name: string, ok = true, checkOk = true) =>
    json({ ok, checks: [{ name, ok: checkOk, detail: '' }] });

  it('keeps the newer answer when an older one arrives after a Refresh', async () => {
    const doctor: Array<(r: Response) => void> = [];
    const daemon: Array<(r: Response) => void> = [];
    serve({
      '/api/doctor': () => new Promise<Response>((done) => doctor.push(done)),
      '/api/ops/daemon-status': () => new Promise<Response>((done) => daemon.push(done)),
    });
    render(<OpsTab />);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await act(async () => { doctor[1](report('newer')); daemon[1](json({ alive: true })); });
    await screen.findByText('newer');
    await act(async () => { doctor[0](report('older')); daemon[0](json({ alive: false })); });
    expect(screen.queryByText('older')).toBeNull();
    expect(screen.getByText('newer')).toBeTruthy();
    expect(screen.getByText('Running')).toBeTruthy();
  });

  it('says "no individual check is listed as failed" only when none is', async () => {
    serve({ '/api/doctor': () => report('broken', false, false) });
    render(<OpsTab />);
    await screen.findByText('broken');
    expect(screen.getByText(/reported a failure/).textContent).not.toContain('no individual check');
  });

  it('gives up on a daemon status that never answers', async () => {
    let aborted = false;
    serve({
      '/api/ops/daemon-status': (_url, init) => new Promise<Response>((_, fail) => {
        init?.signal?.addEventListener('abort', () => { aborted = true; fail(new Error('aborted')); });
      }),
    });
    vi.useFakeTimers();
    render(<OpsTab />);
    await act(async () => { await vi.advanceTimersByTimeAsync(SERVE_DEADLINE_MS); });
    expect(aborted).toBe(true);
    expect(screen.getByText('Status unknown')).toBeTruthy();
  });
});

describe('the Runs search box', () => {
  const noop = () => {};
  const props = (setSearch: (v: string) => void, search = ''): RunFiltersProps => ({
    visibleCount: 0, totalApprox: 0, liveConnected: false, refresh: noop,
    search, setSearch, statusFilter: 'all', setStatusFilter: noop,
    sort: 'newest', setSort: noop, since: '', setSince: noop, until: '', setUntil: noop,
  });
  const box = () => screen.getByRole('searchbox') as HTMLInputElement;
  const type = (value: string) => fireEvent.change(box(), { target: { value } });

  it('applies the text about 250 ms after the last keystroke', () => {
    vi.useFakeTimers();
    const setSearch = vi.fn();
    render(<RunFilters {...props(setSearch)} />);
    type('a');
    act(() => { vi.advanceTimersByTime(100); });
    type('ab');
    expect(box().value).toBe('ab');
    act(() => { vi.advanceTimersByTime(249); });
    expect(setSearch).not.toHaveBeenCalled();
    act(() => { vi.advanceTimersByTime(1); });
    expect(setSearch.mock.calls).toEqual([['ab']]);
  });

  it('applies at once on Enter, and follows a search set elsewhere', () => {
    vi.useFakeTimers();
    const setSearch = vi.fn();
    const view = render(<RunFilters {...props(setSearch)} />);
    type('now');
    fireEvent.keyDown(box(), { key: 'Enter' });
    expect(setSearch).toHaveBeenCalledWith('now');
    view.rerender(<RunFilters {...props(setSearch, 'saved')} />);
    expect(box().value).toBe('saved');
  });

  /** RunFilters over the `?q=` state, as the Runs tab holds it. */
  function OnUrl() {
    const [search, setSearch] = useUrlState('q', '');
    return <><RunFilters {...props(setSearch, search)} /><output>{search}</output></>;
  }
  const appliedText = () => screen.getByRole('status').textContent;
  /** Back or Forward to an entry whose search is `q`. */
  const moveTo = (q: string) => act(() => {
    window.history.replaceState({}, '', q ? `/?q=${q}` : '/');
    window.dispatchEvent(new PopStateEvent('popstate'));
  });

  it('keeps a character typed between applying the text and drawing it', () => {
    vi.useFakeTimers();
    moveTo('');
    render(<OnUrl />);
    type('case=00');
    // A stalled page: the delay ends, and the next key is handled before React draws.
    act(() => {
      vi.advanceTimersByTime(250);
      type('case=007');
    });
    expect(box().value).toBe('case=007');
    act(() => { vi.advanceTimersByTime(250); });
    expect(appliedText()).toBe('case=007');
    expect(box().value).toBe('case=007');
  });

  it('keeps newer typing when the applied text comes back late', () => {
    vi.useFakeTimers();
    const setSearch = vi.fn();
    const view = render(<RunFilters {...props(setSearch)} />);
    type('ab');
    act(() => { vi.advanceTimersByTime(250); });
    type('abc');
    view.rerender(<RunFilters {...props(setSearch, 'ab')} />);
    expect(box().value).toBe('abc');
    act(() => { vi.advanceTimersByTime(250); });
    expect(setSearch.mock.calls).toEqual([['ab'], ['abc']]);
  });

  it('follows Back and Forward, also to a text the box applied itself', () => {
    vi.useFakeTimers();
    moveTo('');
    render(<OnUrl />);
    type('ab');
    act(() => { vi.advanceTimersByTime(250); });
    expect(appliedText()).toBe('ab');
    moveTo('old');
    expect(box().value).toBe('old');
    type('older');
    moveTo('ab');
    expect(box().value).toBe('ab');
    act(() => { vi.advanceTimersByTime(250); });
    expect(appliedText()).toBe('ab');
    moveTo('');
    expect(box().value).toBe('');
  });
});
