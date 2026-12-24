/** Issue #276 — the Incidents tab says which read its rows came from and the time range they span. */
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const incidentList = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { incidentList: () => incidentList(), incidentTransition: vi.fn(), incidentExport: vi.fn() },
}));

import { incidentWindow } from '@/components/dashboard/incidents/incidentWindow';
import IncidentsTab from '@/components/dashboard/tabs/IncidentsTab';

const READ_AT = Date.parse('2026-12-24T09:00:00Z');
const at = (...times: string[]) => times.map((occurred_at) => ({ occurred_at }));
const TWO = at('2026-12-03T08:00:00+02:00', '2026-12-01T10:00:00+00:00');

describe('incidentWindow', () => {
  it('gives the range the rows span in UTC, and "all" only when the server said so', () => {
    expect(incidentWindow(TWO, { total: 2, truncated: false }, READ_AT)).toBe(
      'No time filter; read 2026-12-24T09:00:00Z. Shows all 2 incidents the server holds: '
      + 'occurred from 2026-12-01T10:00:00Z to 2026-12-03T06:00:00Z (UTC).',
    );
  });

  it('a capped list says older ones are missing', () => {
    expect(incidentWindow(TWO, { total: 7, truncated: true }, READ_AT)).toContain(
      'Shows the newest 2 of 7 by occurrence; older ones are not listed',
    );
  });

  it('an older server that does not say whether it capped the list is not read as complete', () => {
    const text = incidentWindow(TWO, {}, READ_AT);
    expect(text).toContain('does not say whether it left any out');
    expect(text).not.toContain('all');
  });

  it('an empty list is "none" only when the server said it is complete', () => {
    expect(incidentWindow([], { total: 0, truncated: false }, READ_AT)).toContain('The server holds no incidents.');
    expect(incidentWindow([], {}, READ_AT)).toContain('does not say whether it left any out');
  });

  it('counts the times it could not read instead of guessing them', () => {
    const page = { total: 3, truncated: false };
    expect(incidentWindow([...TWO, ...at('soon')], page, READ_AT)).toContain(
      '1 incident had an occurrence time that could not be read.',
    );
    expect(incidentWindow(at('soon'), page, READ_AT)).toContain('no time range is shown');
  });
});

describe('Incidents tab', () => {
  beforeEach(() => { incidentList.mockReset(); });

  it('shows the query and the range', async () => {
    incidentList.mockResolvedValue({ ok: true, incidents: [], count: 0, total: 0, truncated: false });
    render(<IncidentsTab />);
    const source = await screen.findByTestId('incident-source');
    expect(source).toHaveTextContent('Source: GET /api/incidents. No time filter; read ');
    expect(source).toHaveTextContent('The server holds no incidents.');
  });

  it('shows no range for a failed read', async () => {
    incidentList.mockResolvedValue({ ok: false, incidents: [], error: 'database is locked' });
    render(<IncidentsTab />);
    expect(await screen.findByText('Error: database is locked')).toBeInTheDocument();
    expect(screen.queryByTestId('incident-source')).toBeNull();
  });
});
