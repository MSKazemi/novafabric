/**
 * Issue #276 — with no `NOVA_ALERTS_*` endpoint, the built-in sources record no alert at all
 * (ADR-0192 D3), so an empty feed is not an all-clear: the tiles read "unknown" or a lower
 * bound, never a confirmed zero, and nothing claims events were recorded locally.
 */
import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AlertRow } from '@/lib/api';

const alertsRecent = vi.fn();
vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { alertsRecent: (...a: unknown[]) => alertsRecent(...a) },
}));

import { alertCounts, alertWindow } from '@/components/dashboard/triage/alertCounts';
import AlertsTab from '@/components/dashboard/tabs/AlertsTab';

const ROW: AlertRow = {
  id: 'a1', timestamp: '2026-11-20T10:00:00Z', event_type: 'ops.seal.verify_failed', severity: 'critical',
  subject: 'capsule:x', outcome: 'delivered', endpoint_id: 'webhook-1', attempts: 1,
};

const OFF = { truncated: false, alerting_configured: false };

describe('alert counts with no alert endpoint configured (pure)', () => {
  it('reads unknown, not zero, when nothing was returned', () => {
    const c = alertCounts({ alerts: [], total: 0, ...OFF }, 100);
    for (const value of [c.recent, c.critical, c.failed]) {
      expect(value.exact).toBe(false);
      expect(value.text).toBe('unknown');
    }
    expect(c.reasons.join(' ')).toMatch(/no alert endpoint is configured/);
  });

  it('keeps the rows it has as lower bounds, and unknown where they show none', () => {
    const c = alertCounts({ alerts: [ROW], total: 1, ...OFF }, 100);
    expect(c.recent.text).toBe('at least 1');
    expect(c.critical.text).toBe('at least 1');
    expect(c.failed.text).toBe('unknown');
  });

  it('does not call an empty feed a confirmed zero', () => {
    const w = alertWindow({ alerts: [], total: 0, ...OFF }, 100);
    expect(w.complete).toBe(false);
    expect(w.text).toMatch(/not a confirmed zero/);
    expect(w.text).not.toMatch(/found none/);
  });

  it('a configured server that read everything still reports an exact zero', () => {
    const c = alertCounts({ alerts: [], total: 0, truncated: false, alerting_configured: true }, 100);
    expect(c.recent.text).toBe('0');
    expect(c.reasons).toEqual([]);
  });
});

describe('AlertsTab with no alert endpoint configured', () => {
  afterEach(() => { alertsRecent.mockReset(); });

  it('says sources record nothing, shows unknown, and never claims a local record', async () => {
    alertsRecent.mockResolvedValue({ alerts: [], total: 0, ...OFF });
    const { container } = render(<AlertsTab />);
    const tiles = await screen.findByTestId('alert-counts');
    expect(tiles).toHaveTextContent('unknown');
    expect(tiles).not.toHaveTextContent('0');
    expect(screen.getByTestId('alerting-off')).toHaveTextContent('record no alert');
    expect(screen.getByTestId('alerting-off')).toHaveTextContent('does not mean nothing failed');
    expect(screen.getByText(/No alerts in the logs this server reads/)).toBeInTheDocument();
    expect(container).not.toHaveTextContent(/recorded locally/);
  });
});
