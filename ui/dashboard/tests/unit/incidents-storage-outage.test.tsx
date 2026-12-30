/**
 * What the Incidents and Storage views read before a server outage is not current: it is marked
 * stale and never shown green, and it is read again when the server is back.
 */
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const incidentList = vi.fn();
const storageStats = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    incidentList: () => incidentList(),
    storageStats: () => storageStats(),
    collectorStatus: async () => ({ detected: true, stale: false, age_seconds: 1, spool_lag: 3 }),
    storageManifestChain: async () => ({ configured: true, available: true, entries: [] }),
    storageValidate: async () => ({ ok: true }),
  },
}));

import IncidentsTab from '@/components/dashboard/tabs/IncidentsTab';
import StorageTab from '@/components/dashboard/tabs/StorageTab';
import { ToastProvider } from '@/lib/ToastContext';

const INCIDENT = {
  id: 'inc-0123abcd4567', title: 'Model served a wrong dosage', severity: 'high', status: 'open',
  classification: 'serious', occurred_at: '2026-12-01T10:00:00+00:00', linked_run_ids: [],
};
const page = (incidents: unknown[]) => ({
  ok: true, incidents, count: incidents.length, total: incidents.length, truncated: false,
});

const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });
const stale = () => screen.queryByTestId('data-state-stale');
const rowState = () => screen.getByTestId('record-state').textContent;

beforeEach(() => {
  incidentList.mockReset();
  storageStats.mockReset();
  // The table is virtualised: without sizes jsdom renders no row.
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe('Incidents tab during an outage', () => {
  const view = (serverReachable: boolean) => (
    <ToastProvider><IncidentsTab serverReachable={serverReachable} /></ToastProvider>
  );

  it('reads the rows stale while the server is unreachable, until a new read answers', async () => {
    incidentList.mockResolvedValue(page([INCIDENT]));
    const tab = render(view(true));
    await screen.findByText(INCIDENT.title);
    expect(rowState()).toBe('active');
    expect(stale()).toBeNull();

    tab.rerender(view(false));
    expect(rowState()).toBe('stale');
    expect(stale()).toBeInTheDocument();
    expect(screen.getByRole('status', { name: 'Server unreachable' })).toHaveTextContent('read before');

    let answer!: (v: unknown) => void;
    incidentList.mockReturnValue(new Promise((r) => { answer = r; }));
    tab.rerender(view(true));
    await flush();
    expect(incidentList).toHaveBeenCalledTimes(2);
    expect(rowState()).toBe('stale');

    answer(page([INCIDENT]));
    await flush();
    expect(rowState()).toBe('active');
    expect(stale()).toBeNull();
  });

  it('does not let "no incidents" read as current while the server is unreachable', async () => {
    incidentList.mockResolvedValue(page([]));
    const tab = render(view(true));
    await screen.findByText('No incidents recorded.');

    tab.rerender(view(false));
    expect(screen.queryByText('No incidents recorded.')).toBeNull();
    expect(screen.getByText('No incidents in the last read.')).toBeInTheDocument();
    expect(stale()).toBeInTheDocument();
  });
});

describe('Storage tab during an outage', () => {
  const STATS = { configured: true, backend_type: 'local-wal', total_chunks: 7 };
  const view = (serverReachable: boolean) => (
    <ToastProvider><StorageTab serverReachable={serverReachable} /></ToastProvider>
  );

  it('marks its figures stale, drops the green check, and reads again when the server is back', async () => {
    storageStats.mockResolvedValue(STATS);
    const tab = render(view(true));
    await screen.findByText('Spool lag');
    fireEvent.click(screen.getByRole('button', { name: 'Validate WORM setup' }));
    await screen.findByText('✓ valid');
    expect(screen.queryAllByTestId('data-state-stale')).toHaveLength(0);

    tab.rerender(view(false));
    expect(screen.queryAllByTestId('data-state-stale').length).toBeGreaterThan(0);
    expect(screen.getByRole('status', { name: 'Server unreachable' })).toHaveTextContent('read before');
    expect(screen.queryByText('✓ valid')).toBeNull();

    let answer!: (v: unknown) => void;
    storageStats.mockReturnValue(new Promise((r) => { answer = r; }));
    tab.rerender(view(true));
    await flush();
    expect(storageStats).toHaveBeenCalledTimes(2);
    expect(screen.queryAllByTestId('data-state-stale').length).toBeGreaterThan(0);

    answer(STATS);
    await flush();
    expect(screen.queryAllByTestId('data-state-stale')).toHaveLength(0);
    expect(screen.queryByText('✓ valid')).toBeNull();
  });
});
