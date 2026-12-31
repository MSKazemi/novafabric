/**
 * The Alerts and Incidents tabs tell active, closed, stale and incomplete apart,
 * from what the API returns and nothing else. No field reports that an alert's condition is
 * active or resolved, or that an incident was resolved, so neither word is ever shown for them.
 */
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AlertRow, IncidentView } from '@/lib/api';
import { ServeApiError } from '@/lib/api';

const alertsRecent = vi.fn();
const incidentList = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    alertsRecent: (...a: unknown[]) => alertsRecent(...a),
    incidentList: (...a: unknown[]) => incidentList(...a),
    incidentTransition: vi.fn(),
    incidentExport: vi.fn(),
  },
}));

import AlertsTab, { ALERTS_POLL_MS } from '@/components/dashboard/tabs/AlertsTab';
import IncidentsTab from '@/components/dashboard/tabs/IncidentsTab';

const ALERT: AlertRow = {
  id: 'a1', timestamp: '2026-11-20T10:00:00Z', event_type: 'ops.backup.failed', severity: 'critical',
  subject: 'backup:nightly', outcome: 'delivered', endpoint_id: 'webhook-1', attempts: 1,
};
const FEED = { alerts: [ALERT], total: 1, truncated: false, alerting_configured: true };

function incident(over: Partial<IncidentView> = {}): IncidentView {
  return {
    id: 'inc-1', title: 'First', classification: 'privacy', severity: 'high', status: 'open',
    occurred_at: '2026-12-01T10:00:00+00:00', aware_at: null, run_ids: [], history: [], deadlines: [],
    nearest_deadline: '2026-12-16T10:00:00+00:00', nearest_obligation: 'art73_2_standard',
    ...over,
  };
}
const list = (incidents: unknown[], over: Record<string, unknown> = {}) => ({
  ok: true, incidents, count: incidents.length, total: incidents.length, truncated: false, ...over,
});

/** The state badges of the table rows, in row order. */
const rowStates = () => screen.queryAllByTestId('record-state').map((el) => el.textContent);

async function flush() {
  await act(async () => {
    for (let i = 0; i < 10; i++) await Promise.resolve();
  });
}

beforeEach(() => {
  alertsRecent.mockReset();
  incidentList.mockReset();
  // The virtualized DataTable renders no row in jsdom's 0 px scroller.
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1200);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('Alerts tab states', () => {
  beforeEach(() => { vi.useFakeTimers(); });

  it('closes the triage panel when the feed it was opened from is refused', async () => {
    alertsRecent.mockResolvedValueOnce(FEED)
      .mockRejectedValue(new ServeApiError(403, 'scope read required'));
    render(<AlertsTab />);
    await flush();
    fireEvent.click(screen.getByRole('button', { name: 'Triage alert ops.backup.failed about backup:nightly' }));
    expect(screen.getByRole('dialog')).toHaveTextContent('backup:nightly');

    await act(async () => { await vi.advanceTimersByTimeAsync(ALERTS_POLL_MS); });
    expect(alertsRecent).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.body).not.toHaveTextContent('backup:nightly');
  });

  it('keeps the triage panel through a refresh that merely fails', async () => {
    alertsRecent.mockResolvedValueOnce(FEED).mockRejectedValue(new Error('boom'));
    render(<AlertsTab />);
    await flush();
    fireEvent.click(screen.getByRole('button', { name: 'Triage alert ops.backup.failed about backup:nightly' }));

    await act(async () => { await vi.advanceTimersByTimeAsync(ALERTS_POLL_MS); });
    expect(alertsRecent).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('dialog')).toHaveTextContent('backup:nightly');
  });

  it('says an alert condition is unknown, never active or resolved, however it was delivered', async () => {
    alertsRecent.mockResolvedValue(FEED);
    render(<AlertsTab />);
    await flush();
    expect(rowStates()).toEqual(['unknown']);
    expect(screen.getByTestId('alert-data-state')).toHaveTextContent('Active or resolved: unknown');
    expect(screen.queryByText(/^(active|resolved)$/i)).toBeNull();
    expect(screen.queryByTestId('data-state-stale')).toBeNull();
    expect(screen.queryByTestId('data-state-partial')).toBeNull();
  });

  it('marks the kept rows stale after a failed refresh, and clears it on success', async () => {
    alertsRecent.mockResolvedValueOnce(FEED).mockRejectedValueOnce(new Error('down')).mockResolvedValue(FEED);
    render(<AlertsTab />);
    await flush();
    act(() => { vi.advanceTimersByTime(ALERTS_POLL_MS); });
    await flush();
    expect(rowStates()).toEqual(['stale']);
    expect(screen.getByTestId('data-state-stale')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry loading alerts' }));
    await flush();
    expect(rowStates()).toEqual(['unknown']);
    expect(screen.queryByTestId('data-state-stale')).toBeNull();
  });

  it('marks rows stale once a paused feed is older than the refresh allows', async () => {
    alertsRecent.mockResolvedValue(FEED);
    render(<AlertsTab />);
    await flush();
    fireEvent.click(screen.getByRole('button', { name: 'Pause auto-refresh' }));
    await flush();
    expect(rowStates()).toEqual(['unknown']);
    act(() => { vi.advanceTimersByTime(5 * ALERTS_POLL_MS); });
    expect(rowStates()).toEqual(['stale']);
  });

  it.each([
    ['the server cut its read', { truncated: true }],
    ['the server does not say whether it read everything', { truncated: undefined }],
    ['alerting is off', { alerting_configured: false }],
  ])('marks the feed incomplete when %s', async (_name, over) => {
    alertsRecent.mockResolvedValue({ ...FEED, ...over });
    render(<AlertsTab />);
    await flush();
    expect(screen.getByTestId('data-state-partial')).toHaveTextContent('partial');
    expect(screen.queryByTestId('data-state-stale')).toBeNull();
  });

  it('says a cut feed with no row is partial, not that no alert was recorded', async () => {
    alertsRecent.mockResolvedValue({ ...FEED, alerts: [], total: 0, truncated: true });
    render(<AlertsTab />);
    await flush();
    expect(screen.getByTestId('alerts-part')).toHaveTextContent('Partial: the server read only the newest part of its alert logs');
    expect(screen.queryByText(/No operational alerts recorded|No alerts in the logs/)).toBeNull();
  });
});

describe('Incidents tab states', () => {
  it('shows open and reported as active, closed as closed, anything else as unknown', async () => {
    incidentList.mockResolvedValue(list([
      incident({ id: 'inc-1', status: 'open' }),
      incident({ id: 'inc-2', title: 'Second', status: 'reported' }),
      incident({ id: 'inc-3', title: 'Third', status: 'closed' }),
      incident({ id: 'inc-4', title: 'Fourth', status: 'archived' }),
      incident({ id: 'inc-5', title: 'Fifth', status: undefined }),
    ]));
    render(<IncidentsTab />);
    await screen.findByRole('button', { name: 'Triage incident First' });
    expect(rowStates()).toEqual(['active', 'active', 'closed', 'unknown', 'unknown']);
    expect(screen.queryByText(/^resolved$/i)).toBeNull();
    expect(screen.getByTestId('incident-data-state')).toHaveTextContent(
      'Closed does not say the problem was resolved',
    );
  });

  it('claims a report was filed only when the record says so', async () => {
    const reported = { kind: 'status', from_value: 'open', to_value: 'reported', at: '2026-12-02T10:00:00Z' };
    const closed = { kind: 'status', from_value: 'open', to_value: 'closed', at: '2026-12-03T10:00:00Z' };
    incidentList.mockResolvedValue(list([
      incident({ id: 'inc-1', title: 'First', status: 'reported' }),
      incident({ id: 'inc-2', title: 'Second', status: 'closed', history: [reported] }),
      incident({ id: 'inc-3', title: 'Third', status: 'closed', history: [] }),
      incident({ id: 'inc-4', title: 'Fourth', status: 'closed', history: undefined }),
      incident({ id: 'inc-5', title: 'Fifth', status: 'archived' }),
      incident({ id: 'inc-6', title: 'Sixth', status: 'closed', history: [closed] }),
    ]));
    render(<IncidentsTab />);
    await screen.findByRole('button', { name: 'Triage incident First' });
    expect(screen.getAllByTestId('incident-filing').map((el) => el.textContent)).toEqual([
      '✓ filedArt.73 2_standard',
      '✓ filedArt.73 2_standard',
      'filing unknownArt.73 2_standard',
      'filing unknownArt.73 2_standard',
      'filing unknownArt.73 2_standard',
      'not marked reportedArt.73 2_standard',
    ]);
  });

  it('keeps the rows of a failed refresh, marked stale and not active', async () => {
    incidentList
      .mockResolvedValueOnce(list([incident()]))
      .mockResolvedValueOnce({ ok: false, incidents: [], error: 'database is locked' })
      .mockResolvedValue(list([incident()]));
    render(<IncidentsTab />);
    await screen.findByRole('button', { name: 'Triage incident First' });
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await flush();
    expect(rowStates()).toEqual(['stale']);
    expect(screen.getByTestId('data-state-stale')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(/Stale: could not refresh incidents.*database is locked/);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await flush();
    expect(rowStates()).toEqual(['active']);
    expect(screen.queryByTestId('data-state-stale')).toBeNull();
  });

  it('drops the rows when the refresh is refused', async () => {
    incidentList
      .mockResolvedValueOnce(list([incident()]))
      .mockRejectedValue(new ServeApiError(403, 'scope read required'));
    render(<IncidentsTab />);
    fireEvent.click(await screen.findByRole('button', { name: 'Triage incident First' }));
    fireEvent.click(screen.getByRole('button', { name: 'Refresh', hidden: true }));
    await flush();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByText('First')).toBeNull();
    expect(screen.getByText(/Access refused \(scope read required\)/)).toBeInTheDocument();
    expect(screen.queryByTestId('data-state-stale')).toBeNull();
  });

  it.each([
    ['fails', () => Promise.reject(new Error('down'))],
    ['is answered ok:false', () => Promise.resolve({ ok: false, incidents: [] })],
    ['is refused', () => Promise.reject(new ServeApiError(403, 'scope read required'))],
  ])('withdraws the sidebar open count when a refresh %s', async (_name, refresh) => {
    incidentList
      .mockResolvedValueOnce(list([incident()]))
      .mockImplementationOnce(refresh)
      .mockResolvedValue(list([incident()]));
    const onCountChange = vi.fn();
    render(<IncidentsTab onCountChange={onCountChange} />);
    await screen.findByRole('button', { name: 'Triage incident First' });
    expect(onCountChange).toHaveBeenLastCalledWith(1);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await flush();
    expect(onCountChange).toHaveBeenLastCalledWith(undefined);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await flush();
    expect(onCountChange).toHaveBeenLastCalledWith(1);
  });

  /** A read the test answers when it chooses. */
  function held() {
    let resolve!: (value: unknown) => void;
    let reject!: (reason: unknown) => void;
    const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
    return { promise, resolve, reject };
  }

  /** The list is shown, then two refreshes are in flight: the older one and the newer one. */
  async function twoRefreshes(onCountChange: (n: number | string | undefined) => void) {
    const older = held();
    const newer = held();
    incidentList
      .mockResolvedValueOnce(list([incident()]))
      .mockReturnValueOnce(older.promise)
      .mockReturnValueOnce(newer.promise);
    render(<IncidentsTab onCountChange={onCountChange} />);
    await screen.findByRole('button', { name: 'Triage incident First' });
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    return { older, newer };
  }

  it('an older read cannot clear the stale mark of a newer failure', async () => {
    const onCountChange = vi.fn();
    const { older, newer } = await twoRefreshes(onCountChange);
    newer.reject(new Error('down'));
    await flush();
    older.resolve(list([incident()]));
    await flush();
    expect(rowStates()).toEqual(['stale']);
    expect(onCountChange).toHaveBeenLastCalledWith(undefined);
  });

  it('an older read cannot restore rows a newer refusal removed', async () => {
    const onCountChange = vi.fn();
    const { older, newer } = await twoRefreshes(onCountChange);
    newer.reject(new ServeApiError(403, 'scope read required'));
    await flush();
    older.resolve(list([incident()]));
    await flush();
    expect(screen.queryByText('First')).toBeNull();
    expect(screen.getByText(/Access refused/)).toBeInTheDocument();
    expect(onCountChange).toHaveBeenLastCalledWith(undefined);
  });

  it('an older failure cannot mark the rows of a newer read stale', async () => {
    const onCountChange = vi.fn();
    const { older, newer } = await twoRefreshes(onCountChange);
    newer.resolve(list([incident()]));
    await flush();
    older.reject(new Error('down'));
    await flush();
    expect(rowStates()).toEqual(['active']);
    expect(onCountChange).toHaveBeenLastCalledWith(1);
  });

  it('does not turn a failed refresh of an empty list into "No incidents recorded"', async () => {
    incidentList.mockResolvedValueOnce(list([])).mockRejectedValue(new Error('down'));
    render(<IncidentsTab />);
    await screen.findByText('No incidents recorded.');
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await flush();
    expect(screen.queryByText('No incidents recorded.')).toBeNull();
    expect(screen.getByText(/down/)).toBeInTheDocument();
  });

  it.each([
    ['the list was capped', { total: 7, truncated: true }],
    ['the server does not say whether it capped the list', { total: undefined, truncated: undefined }],
  ])('marks the list incomplete when %s', async (_name, over) => {
    incidentList.mockResolvedValue(list([incident()], over));
    render(<IncidentsTab />);
    await screen.findByRole('button', { name: 'Triage incident First' });
    expect(within(screen.getByTestId('incident-data-state')).getByTestId('data-state-partial'))
      .toHaveTextContent('partial');
  });

  it('a complete list is not marked incomplete or stale', async () => {
    incidentList.mockResolvedValue(list([incident()]));
    render(<IncidentsTab />);
    await screen.findByRole('button', { name: 'Triage incident First' });
    expect(screen.queryByTestId('data-state-partial')).toBeNull();
    expect(screen.queryByTestId('data-state-stale')).toBeNull();
  });
});
