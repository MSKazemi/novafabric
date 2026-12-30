/**
 * Incidents tab: the server answers a failed incident-store read with HTTP 200,
 * `ok: false` and an empty list. The tab showed "No incidents recorded." and reported
 * 0 open incidents to the sidebar. It now shows the failure and reports no count; a
 * capped list says how many incidents exist.
 */
import { render, screen, waitFor, cleanup } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { IncidentView } from '@/lib/api';

const incidentList = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    incidentList: (...a: unknown[]) => incidentList(...a),
    incidentTransition: vi.fn(),
    incidentExport: vi.fn(),
  },
}));

import IncidentsTab from '@/components/dashboard/tabs/IncidentsTab';

const open: IncidentView = {
  id: 'inc-1',
  title: 'Model leaked data',
  classification: 'privacy',
  severity: 'high',
  status: 'open',
  occurred_at: '2026-12-01T10:00:00+00:00',
  aware_at: null,
  run_ids: [],
  deadlines: [],
};

beforeEach(() => {
  incidentList.mockReset();
  // DataTable is virtualized (TanStack): jsdom reports a 0 px scroller, so no row
  // would render at all. Give the scroller and rows a size, as the other table tests do.
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
});

afterEach(() => {
  vi.restoreAllMocks();
});

/** The incident's row: its Triage button is labelled with the incident title. */
const rowFor = (title: string) => screen.findByRole('button', { name: `Triage incident ${title}` });

/** An element whose own text content is exactly `text`, however it is split into nodes. */
const exactText = (text: string) => (_: string, el: Element | null) =>
  el !== null && el.textContent === text && Array.from(el.children).every((c) => c.textContent !== text);

describe('IncidentsTab failed list', () => {
  it('an ok:false answer is shown as a failure, not as "No incidents recorded"', async () => {
    incidentList.mockResolvedValue({ ok: false, incidents: [], error: 'database is locked' });
    const onCountChange = vi.fn();
    render(<IncidentsTab onCountChange={onCountChange} />);
    expect(await screen.findByText('Error: database is locked')).toBeTruthy();
    expect(screen.queryByText('No incidents recorded.')).toBeNull();
    // No count, not a count of zero: the sidebar shows no badge.
    expect(onCountChange.mock.calls).toEqual([[undefined]]);
  });

  it('an ok:false answer without an error text still says it failed', async () => {
    incidentList.mockResolvedValue({ ok: false, incidents: [] });
    render(<IncidentsTab />);
    expect(await screen.findByText('Error: the server reported a failure listing incidents')).toBeTruthy();
  });

  it('a capped list says how many incidents exist', async () => {
    incidentList.mockResolvedValue({ ok: true, incidents: [open], count: 1, total: 7, truncated: true });
    render(<IncidentsTab />);
    expect(await screen.findByTestId('incidents-part')).toHaveTextContent('Showing the newest 1 of 7 incidents; the open count covers only these.');
  });

  it('a capped list reports at least its open count, and no number when none of it is open', async () => {
    incidentList.mockResolvedValue({ ok: true, incidents: [open], count: 1, total: 900, truncated: true });
    const onCountChange = vi.fn();
    render(<IncidentsTab onCountChange={onCountChange} />);
    await waitFor(() => expect(onCountChange).toHaveBeenLastCalledWith('1+'));
    cleanup();

    incidentList.mockResolvedValue({ ok: true, incidents: [{ ...open, status: 'closed' }], count: 1, total: 900, truncated: true });
    onCountChange.mockClear();
    render(<IncidentsTab onCountChange={onCountChange} />);
    await screen.findByTestId('incidents-part');
    expect(onCountChange.mock.calls).toEqual([[undefined]]);
  });

  it('a complete good list has no failure and no cap note, and reports the open count', async () => {
    incidentList.mockResolvedValue({ ok: true, incidents: [open], count: 1, total: 1, truncated: false });
    const onCountChange = vi.fn();
    render(<IncidentsTab onCountChange={onCountChange} />);
    expect(await rowFor('Model leaked data')).toBeTruthy();
    expect(screen.getByText(exactText('Model leaked data'))).toBeTruthy();
    await waitFor(() => expect(onCountChange).toHaveBeenCalledWith(1));
    expect(screen.queryByText(/^Error:/)).toBeNull();
    expect(screen.queryByText(/Showing the newest/)).toBeNull();
  });

  it('an empty good list still says "No incidents recorded."', async () => {
    incidentList.mockResolvedValue({ ok: true, incidents: [], count: 0, total: 0, truncated: false });
    render(<IncidentsTab />);
    expect(await screen.findByText('No incidents recorded.')).toBeTruthy();
  });
});
