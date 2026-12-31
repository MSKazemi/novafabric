/** Load more and Retry change the page without a word: the pressed button also says how it ended. */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const answers = new Map<string, ReturnType<typeof vi.fn>>();
const read = (name: string) => {
  let fn = answers.get(name);
  if (!fn) answers.set(name, (fn = vi.fn(() => new Promise(() => {}))));
  return fn;
};

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  // Every call a test does not answer stays unanswered.
  api: new Proxy({}, {
    get: (_t, k: string) => k === 'reports'
      ? { catalog: read('reports.catalog'), fetch: read('reports.fetch'), export: read('reports.export') }
      // Home waits for this read before it asks for the evidence counts.
      : k === 'serverVersion' ? () => Promise.reject(new Error('not stubbed')) : read(k),
  }),
  getConnection: () => ({ token: 'tok', base: 'http://nova.test' }),
}));

import ComplianceTab from '@/components/dashboard/tabs/ComplianceTab';
import HomeTab from '@/components/dashboard/tabs/HomeTab';
import KGTab from '@/components/dashboard/tabs/KGTab';
import RegistryTab from '@/components/dashboard/tabs/RegistryTab';
import ReportsTab from '@/components/dashboard/tabs/ReportsTab';
import { LoadFailedNotice } from '@/components/ui/SuggestionsNotice';
import TruncationNotice from '@/components/ui/TruncationNotice';
import { resetCapabilityStore } from '@/lib/featureGate';
import { ToastProvider } from '@/lib/ToastContext';
import { resetServerVersionCache } from '@/lib/versionContract';

const said = () => screen.getByTestId('announcer').textContent;
const show = (view: ReactNode) => render(<ToastProvider>{view}</ToastProvider>);

beforeEach(() => {
  answers.clear();
  resetServerVersionCache();
  resetCapabilityStore();
  vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})));
});
afterEach(() => { vi.unstubAllGlobals(); });

describe('Load more', () => {
  const notice = (busy: boolean, shown: number, total?: number, approximate = false) => (
    <ToastProvider>
      <TruncationNotice shown={shown} total={total} approximate={approximate} hasMore loadingMore={busy} onLoadMore={vi.fn()} />
    </ToastProvider>
  );

  it.each([
    [250, true, 'Showing 100 of ~250.'],
    [250, false, 'Showing 100 of 250.'],
    [undefined, false, 'Showing 100.'],
  ])('says how much is shown when it ends (total %s, approximate %s)', (total, approximate, verdict) => {
    const { rerender } = render(notice(false, 50, total, approximate));
    fireEvent.click(screen.getByRole('button', { name: /Load more/ }));
    rerender(notice(true, 50, total, approximate));
    rerender(notice(false, 100, total, approximate));
    expect(said()).toBe(verdict);
  });

  it('says nothing about a load nobody asked for, or about a list that was taken away', () => {
    const { rerender } = render(notice(false, 50, 250));
    rerender(notice(true, 50, 250));
    rerender(notice(false, 100, 250));
    expect(said()).toBe('');
    fireEvent.click(screen.getByRole('button', { name: /Load more/ }));
    rerender(notice(true, 100, 250));
    // A refusal clears the list; its alert says why.
    rerender(notice(false, 0));
    expect(said()).toBe('');
  });
});

describe('Retry', () => {
  const notice = (retrying: boolean, error: string | null) => (
    <ToastProvider>
      <LoadFailedNotice what="run ids" effect="Type the id." error={error} retrying={retrying} onRetry={vi.fn()} />
    </ToastProvider>
  );

  it.each([
    [null, 'Retry of run ids: loaded.'],
    ['503', 'Retry of run ids: failed again.'],
  ])('says how it ended (%s), and nothing for a read nobody asked for', (error, verdict) => {
    const { rerender } = render(notice(false, '503'));
    rerender(notice(true, '503'));
    rerender(notice(false, error));
    expect(said()).toBe('');
    rerender(notice(false, '503'));
    fireEvent.click(screen.getByRole('button', { name: 'Retry loading run ids' }));
    rerender(notice(true, '503'));
    rerender(notice(false, error));
    expect(said()).toBe(verdict);
  });
});

/** Every view with a retry of its own has to say when its read has ended. */
describe('each view says how its retry ended', () => {
  const down = () => Promise.reject(new Error('503 down'));
  const once = (name: string, then: () => unknown) => read(name).mockImplementation(then).mockImplementationOnce(down);
  const fetchOnce = (path: string, body: unknown) => {
    let asked = 0;
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (!String(url).includes(path)) return new Promise(() => {});
      return Promise.resolve(asked++ === 0 ? new Response('{}', { status: 500 }) : new Response(JSON.stringify(body)));
    }));
  };
  const press = async (name: string) => {
    const button = await screen.findByRole('button', { name: `Retry loading ${name}` });
    await act(async () => { fireEvent.click(button); });
  };

  const VIEWS: Array<[string, () => void, ReactNode]> = [
    ['system health', () => fetchOnce('/api/health', { db_path: '/tmp/x.db', schema_version: 1, backend_type: 'sqlite' }), <HomeTab onNavigate={() => {}} />],
    ['the 7-day cost summary', () => fetchOnce('/api/cost/report', { ok: false }), <HomeTab onNavigate={() => {}} />],
    ['evidence bundle counts', () => once('listEvidence', async () => ({ total: 0, count: 0, bundles: [] })), <HomeTab onNavigate={() => {}} />],
    ['the run list', () => once('listRuns', async () => ({ runs: [] })), <ComplianceTab />],
    ['the report charts', () => {
      read('reports.fetch').mockResolvedValue({ columns: ['a'], rows: [{ a: 1 }], count: 1 });
      once('reports.catalog', async () => ({ reports: [] }));
    }, <ReportsTab />],
    ['the KG store status', () => once('kgStatus', async () => ({ store: 'kuzu', store_health: 'ok', db_path: '/tmp/x', edge_count: 0 })), <KGTab />],
  ];

  it.each(VIEWS)('%s', async (what, answer, view) => {
    answer();
    show(view);
    await press(what);
    await waitFor(() => expect(said()).toBe(`Retry of ${what}: loaded.`));
  });

  it('suggestions in the register dialog', async () => {
    read('listAssets').mockResolvedValue({ assets: [] });
    // The list's own read of suggestions comes first and is not the one retried.
    read('getSuggestions').mockResolvedValueOnce({ suggestions: [] }).mockImplementationOnce(down).mockResolvedValue({ suggestions: [] });
    show(<RegistryTab onFlash={() => {}} refreshTick={0} />);
    await waitFor(() => expect(read('getSuggestions')).toHaveBeenCalledTimes(1));
    fireEvent.click(await screen.findByRole('button', { name: '+ Register asset' }));
    await press('suggestions from recent runs');
    await waitFor(() => expect(said()).toBe('Retry of suggestions from recent runs: loaded.'));
  });

  it('a retry that fails again', async () => {
    read('listEvidence').mockImplementation(down);
    show(<HomeTab onNavigate={() => {}} />);
    await press('evidence bundle counts');
    await waitFor(() => expect(said()).toBe('Retry of evidence bundle counts: failed again.'));
    expect(screen.getByRole('button', { name: 'Retry loading evidence bundle counts' })).toBeEnabled();
  });
});
