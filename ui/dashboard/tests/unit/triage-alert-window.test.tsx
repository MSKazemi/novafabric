/**
 * Issue #276 — the Alerts tab names the query behind its tiles and the time range of the rows it
 * holds, and says whether anything outside that range may exist. An empty feed the server did not
 * prove it read in full is never shown as a confirmed zero.
 */
import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AlertRow } from '@/lib/api';

const alertsRecent = vi.fn();
vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { alertsRecent: (...a: unknown[]) => alertsRecent(...a) },
}));

import { alertWindow } from '@/components/dashboard/triage/alertCounts';
import AlertsTab from '@/components/dashboard/tabs/AlertsTab';

function row(i: number, timestamp: string): AlertRow {
  return {
    id: `a${i}`, timestamp, event_type: 'ops.quota.breached', severity: 'warning',
    subject: 'quota:capsules', outcome: 'emitted', endpoint_id: null, attempts: 0,
  };
}

const OLD = row(1, '2026-11-18T08:30:00+00:00');
const MID = row(2, '2026-11-19T12:00:00Z');
const NEW = row(3, '2026-11-20T10:00:00+02:00'); // 08:00 UTC

describe('alertWindow (pure)', () => {
  it('reports the oldest and newest row in UTC, whatever order or offset the rows carry', () => {
    const w = alertWindow({ alerts: [MID, NEW, OLD], total: 3, truncated: false }, 100);
    expect(w.count).toBe(3);
    expect(w.oldest).toBe('2026-11-18T08:30:00Z');
    expect(w.newest).toBe('2026-11-20T08:00:00Z');
    expect(w.complete).toBe(true);
    expect(w.text).toContain('Shows all 3 alerts the server holds, from 2026-11-18T08:30:00Z to 2026-11-20T08:00:00Z (UTC).');
  });

  it('says outside alerts may exist when the read was not provably complete', () => {
    const w = alertWindow({ alerts: [OLD, MID], total: 2, truncated: true }, 100);
    expect(w.complete).toBe(false);
    expect(w.text).toContain('Shows the 2 alerts returned');
    expect(w.text).toContain('Alerts outside this range may exist and are not listed.');
    expect(w.text).not.toContain('all 2 alerts');
  });

  it('an empty feed read in full is a confirmed zero', () => {
    const w = alertWindow({ alerts: [], total: 0, truncated: false }, 100);
    expect(w.oldest).toBeNull();
    expect(w.text).toMatch(/read all of its alert logs and found none/);
  });

  it('an empty feed that was not proven complete is not a confirmed zero', () => {
    const w = alertWindow({ alerts: [], total: 0 }, 100);
    expect(w.complete).toBe(false);
    expect(w.text).toMatch(/not a confirmed zero/);
    expect(w.text).not.toMatch(/found none/);
  });

  it('leaves a row with an unreadable timestamp out of the range and says so', () => {
    const w = alertWindow({ alerts: [OLD, row(9, 'not-a-time')], total: 2, truncated: false }, 100);
    expect(w.oldest).toBe('2026-11-18T08:30:00Z');
    expect(w.newest).toBe('2026-11-18T08:30:00Z');
    expect(w.text).toContain('1 alert has a timestamp that could not be read and is outside this range.');
  });

  it('when no timestamp can be read, gives no range', () => {
    const w = alertWindow({ alerts: [row(9, 'x')], total: 1, truncated: false }, 100);
    expect(w.oldest).toBeNull();
    expect(w.newest).toBeNull();
    expect(w.text).toContain('No timestamp could be read');
  });
});

describe('AlertsTab source line', () => {
  afterEach(() => { alertsRecent.mockReset(); });

  it('names the request and the range the rows cover', async () => {
    alertsRecent.mockResolvedValue({ alerts: [OLD, NEW], total: 2, truncated: false, alerting_configured: true });
    render(<AlertsTab />);
    const src = await screen.findByTestId('alert-source');
    expect(src).toHaveTextContent('GET /api/alerts/recent?limit=100');
    expect(src).toHaveTextContent('from 2026-11-18T08:30:00Z to 2026-11-20T08:00:00Z (UTC)');
    expect(src).toHaveTextContent('Shows all 2 alerts the server holds');
    expect(alertsRecent).toHaveBeenCalledWith(100);
  });

  it('does not call a truncated read the whole feed', async () => {
    alertsRecent.mockResolvedValue({ alerts: [OLD], total: 1, truncated: true, alerting_configured: true });
    render(<AlertsTab />);
    const src = await screen.findByTestId('alert-source');
    expect(src).toHaveTextContent('Alerts outside this range may exist');
    expect(src).not.toHaveTextContent('the server holds');
  });

  it('does not call a feed with unreadable log lines complete', async () => {
    alertsRecent.mockResolvedValue({
      alerts: [OLD], total: 1, truncated: false, unreadable_lines: 2, alerting_configured: true,
    });
    render(<AlertsTab />);
    const src = await screen.findByTestId('alert-source');
    expect(src).not.toHaveTextContent('the server holds');
    expect(screen.getByRole('note', { name: 'Why the counts are lower bounds' })).toHaveTextContent(
      'the server could not read 2 lines of its alert logs, so an alert may be missing',
    );
    expect(screen.getByTestId('alert-counts')).toHaveTextContent('at least 1');
  });

  it('an empty feed with an unreadable line never says none was recorded', async () => {
    alertsRecent.mockResolvedValue({
      alerts: [], total: 0, truncated: false, unreadable_lines: 1, alerting_configured: true,
    });
    render(<AlertsTab />);
    expect(await screen.findByTestId('alerts-part')).toHaveTextContent(
      '1 line of the alert logs could not be read, and no alert was found in the rest.',
    );
    expect(screen.queryByText('No operational alerts recorded.')).toBeNull();
  });

  it('an empty, unproven feed reads as unknown, not zero', async () => {
    alertsRecent.mockResolvedValue({ alerts: [], total: 0, alerting_configured: true });
    render(<AlertsTab />);
    expect(await screen.findByTestId('alert-source')).toHaveTextContent('not a confirmed zero');
  });
});
