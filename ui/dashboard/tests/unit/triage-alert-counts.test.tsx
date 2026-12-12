/**
 * Issue #276 — the Alerts tab's summary counts say "N" only when the server's bounded read
 * proves nothing was left unread; otherwise "at least N" with the reason. A truncated count is
 * never presented as the total.
 */
import { render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AlertRow } from '@/lib/api';

const alertsRecent = vi.fn();
vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { alertsRecent: (...a: unknown[]) => alertsRecent(...a) },
}));

import { alertCounts } from '@/components/dashboard/triage/alertCounts';
import AlertsTab from '@/components/dashboard/tabs/AlertsTab';

function row(i: number, over: Partial<AlertRow> = {}): AlertRow {
  return {
    id: `a${i}`, timestamp: '2026-11-20T10:00:00+00:00', event_type: 'ops.quota.breached',
    severity: 'warning', subject: 'quota:capsules', outcome: 'emitted', endpoint_id: null, attempts: 0,
    ...over,
  };
}

const CRIT = row(1, { severity: 'critical' });
const FAILED = row(2, { outcome: 'failed', endpoint_id: 'webhook-1', attempts: 3 });

describe('alertCounts (pure)', () => {
  it('is exact when the server read everything and counted fewer than a page', () => {
    const c = alertCounts({ alerts: [CRIT, FAILED], total: 2, truncated: false }, 100);
    expect(c.recent).toEqual({ n: 2, exact: true, text: '2' });
    expect(c.critical).toEqual({ n: 1, exact: true, text: '1' });
    expect(c.failed).toEqual({ n: 1, exact: true, text: '1' });
    expect(c.reasons).toEqual([]);
  });

  it('an empty feed the server read in full is an exact zero', () => {
    const c = alertCounts({ alerts: [], total: 0, truncated: false }, 100);
    expect(c.recent.text).toBe('0');
    expect(c.recent.exact).toBe(true);
    expect(c.reasons).toEqual([]);
  });

  it('a cut byte window makes every count a lower bound', () => {
    const c = alertCounts({ alerts: [CRIT, FAILED], total: 2, truncated: true }, 100);
    expect(c.recent.text).toBe('at least 2');
    expect(c.critical.text).toBe('at least 1');
    expect(c.failed.text).toBe('at least 1');
    expect(c.reasons.join(' ')).toMatch(/newest part of its alert logs/);
  });

  it('a server that omits `truncated` gives no proof, so the counts are lower bounds', () => {
    const c = alertCounts({ alerts: [CRIT], total: 1 }, 100);
    expect(c.recent).toEqual({ n: 1, exact: false, text: 'at least 1' });
    expect(c.reasons.join(' ')).toMatch(/does not report whether it read/);
  });

  it('a total at or above the page limit is "at least" the server total, never the page size', () => {
    const rows = [CRIT, FAILED, row(3)];
    const c = alertCounts({ alerts: rows, total: 7, truncated: false }, 3);
    expect(c.recent).toEqual({ n: 7, exact: false, text: 'at least 7' });
    // Per-row counts only cover the 3 rows shown.
    expect(c.shown).toBe(3);
    expect(c.critical.text).toBe('at least 1');
    expect(c.failed.text).toBe('at least 1');
    expect(c.reasons.join(' ')).toMatch(/per-log row cap/);
  });

  it('without a usable total, a full page is "at least" the rows shown', () => {
    const rows = [CRIT, FAILED, row(3)];
    const c = alertCounts({ alerts: rows, truncated: false }, 3);
    expect(c.recent.text).toBe('at least 3');
    expect(c.reasons.join(' ')).toMatch(/at most 3 alerts and did not report how many/);
  });

  it('a total smaller than the rows shown is ignored, not trusted', () => {
    const c = alertCounts({ alerts: [CRIT, FAILED], total: 1, truncated: false }, 100);
    expect(c.recent.n).toBe(2);
    expect(c.recent.exact).toBe(true);
  });
});

describe('AlertsTab summary tiles', () => {
  afterEach(() => { alertsRecent.mockReset(); });

  it('shows plain counts and no lower-bound note when the read was complete', async () => {
    alertsRecent.mockResolvedValue({ alerts: [CRIT, FAILED], total: 2, truncated: false, alerting_configured: true });
    render(<AlertsTab />);
    const tiles = await screen.findByTestId('alert-counts');
    expect(within(tiles).getByText('recent alerts').nextElementSibling).toHaveTextContent(/^2$/);
    expect(within(tiles).queryByText(/at least/)).not.toBeInTheDocument();
    expect(screen.queryByRole('note', { name: 'Why the counts are lower bounds' })).not.toBeInTheDocument();
  });

  it('says "at least N" and why when the server truncated its read', async () => {
    alertsRecent.mockResolvedValue({ alerts: [CRIT, row(3)], total: 2, truncated: true, alerting_configured: true });
    render(<AlertsTab />);
    const tiles = await screen.findByTestId('alert-counts');
    expect(within(tiles).getByText('recent alerts').nextElementSibling).toHaveTextContent(/^at least 2$/);
    expect(within(tiles).getByText('lower bound')).toBeInTheDocument();
    expect(within(tiles).getByText('critical').nextElementSibling).toHaveTextContent(/^at least 1$/);
    expect(within(tiles).getAllByText('of the 2 shown')).toHaveLength(2);
    const note = screen.getByRole('note', { name: 'Why the counts are lower bounds' });
    expect(note).toHaveTextContent(/older alerts were not counted/);
    expect(note).toHaveTextContent('nova audit-log export');
  });
});
