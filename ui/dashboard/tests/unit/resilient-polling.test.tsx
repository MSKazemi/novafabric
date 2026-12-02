/**
 * Issue #282 — polling pauses while the tab is hidden or offline, resumes at
 * once when it is back, backs off (capped, jittered) after failures, never has
 * two requests in flight, and a failed refresh keeps the last good data while
 * saying it is not current. Fake timers throughout.
 */
import { act, render, renderHook, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { usePolling } from '@/lib/usePolling';
import { useLivePoll } from '@/lib/useLivePoll';
import { POLL_BACKOFF_MAX_MS, pollPhase } from '@/lib/pollFreshness';

const alertsRecent = vi.fn();
vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { alertsRecent: (...a: unknown[]) => alertsRecent(...a) },
}));

import AlertsTab, { ALERTS_POLL_MS } from '@/components/dashboard/tabs/AlertsTab';

function setHidden(value: boolean) {
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => value });
  document.dispatchEvent(new Event('visibilitychange'));
}

function setOnline(value: boolean) {
  for (const nav of new Set([window.navigator, globalThis.navigator])) {
    if (nav) Object.defineProperty(nav, 'onLine', { configurable: true, get: () => value });
  }
  window.dispatchEvent(new Event(value ? 'online' : 'offline'));
}

/** Let settled promise callbacks run (fake timers do not flush microtasks by themselves). */
async function flush() {
  await act(async () => {
    for (let i = 0; i < 10; i++) await Promise.resolve();
  });
}

/** The freshness indicator's announced words (scoped: other panels may have status regions). */
function freshness(): HTMLElement {
  const el = document.querySelector<HTMLElement>('[data-freshness] [role="status"]');
  if (!el) throw new Error('no freshness indicator rendered');
  return el;
}

beforeEach(() => {
  vi.useFakeTimers();
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
  for (const nav of new Set([window.navigator, globalThis.navigator])) {
    if (nav) Object.defineProperty(nav, 'onLine', { configurable: true, get: () => true });
  }
});

afterEach(() => {
  vi.useRealTimers();
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
  for (const nav of new Set([window.navigator, globalThis.navigator])) {
    if (nav) Object.defineProperty(nav, 'onLine', { configurable: true, get: () => true });
  }
  alertsRecent.mockReset();
});

describe('usePolling', () => {
  it('polls at the interval while visible', () => {
    const fn = vi.fn();
    renderHook(() => usePolling(fn, 1000));
    act(() => { vi.advanceTimersByTime(3000); });
    expect(fn).toHaveBeenCalledTimes(3);
  });

  it('pauses while the tab is hidden and fires at once when it is visible again', () => {
    const fn = vi.fn();
    renderHook(() => usePolling(fn, 1000));
    act(() => { setHidden(true); });
    act(() => { vi.advanceTimersByTime(60_000); });
    expect(fn).not.toHaveBeenCalled();
    act(() => { setHidden(false); });
    expect(fn).toHaveBeenCalledTimes(1);
    act(() => { vi.advanceTimersByTime(1000); });
    expect(fn).toHaveBeenCalledTimes(2);
  });

  it('pauses while the browser is offline and fires at once on `online`', () => {
    const fn = vi.fn();
    renderHook(() => usePolling(fn, 1000));
    act(() => { setOnline(false); });
    act(() => { vi.advanceTimersByTime(60_000); });
    expect(fn).not.toHaveBeenCalled();
    act(() => { setOnline(true); });
    expect(fn).toHaveBeenCalledTimes(1);
  });

  it('backs off exponentially after failures, capped, and resets on success', async () => {
    let fail = true;
    const fn = vi.fn(() => (fail ? Promise.reject(new Error('down')) : Promise.resolve()));
    // random() = 1 → the top of each jitter window, i.e. interval · 2^n.
    renderHook(() => usePolling(fn, 1000, true, { random: () => 1 }));

    const callTimes: number[] = [];
    let t = 0;
    for (let i = 0; i < 12; i++) {
      // Step in 1 s increments until the next call lands.
      const before = fn.mock.calls.length;
      while (fn.mock.calls.length === before) {
        act(() => { vi.advanceTimersByTime(1000); });
        t += 1000;
        await flush();
      }
      callTimes.push(t);
    }
    const gaps = callTimes.slice(1).map((x, i) => x - callTimes[i]);
    expect(gaps.slice(0, 4)).toEqual([2000, 4000, 8000, 16000]);
    expect(Math.max(...gaps)).toBe(POLL_BACKOFF_MAX_MS);

    fail = false;
    const before = fn.mock.calls.length;
    act(() => { vi.advanceTimersByTime(POLL_BACKOFF_MAX_MS); });
    await flush();
    expect(fn.mock.calls.length).toBe(before + 1);
    // Healthy again: back to the plain interval.
    act(() => { vi.advanceTimersByTime(1000); });
    await flush();
    expect(fn.mock.calls.length).toBe(before + 2);
  });

  it('never starts a second call while one is in flight', async () => {
    let release: () => void = () => {};
    const fn = vi.fn(() => new Promise<void>((r) => { release = r; }));
    renderHook(() => usePolling(fn, 1000));
    act(() => { vi.advanceTimersByTime(1000); });
    expect(fn).toHaveBeenCalledTimes(1);
    act(() => { vi.advanceTimersByTime(10_000); setHidden(true); setHidden(false); });
    expect(fn).toHaveBeenCalledTimes(1);
    release();
    await flush();
    act(() => { vi.advanceTimersByTime(1000); });
    expect(fn).toHaveBeenCalledTimes(2);
  });

  it('stops entirely when disabled or unmounted', () => {
    const fn = vi.fn();
    const { rerender, unmount } = renderHook(({ on }) => usePolling(fn, 1000, on), { initialProps: { on: false } });
    act(() => { vi.advanceTimersByTime(5000); });
    expect(fn).not.toHaveBeenCalled();
    rerender({ on: true });
    act(() => { vi.advanceTimersByTime(1000); });
    expect(fn).toHaveBeenCalledTimes(1);
    unmount();
    act(() => { vi.advanceTimersByTime(5000); setOnline(true); setHidden(false); });
    expect(fn).toHaveBeenCalledTimes(1);
  });
});

describe('useLivePoll', () => {
  it('keeps the last good data after a failed refresh and labels it not current', async () => {
    let n = 0;
    const fetcher = vi.fn(() => (++n === 1 ? Promise.resolve('first') : Promise.reject(new Error('503'))));
    const { result } = renderHook(() => useLivePoll(fetcher, 1000, true, { random: () => 0 }));
    await flush();
    expect(result.current.data).toBe('first');
    expect(pollPhase(result.current.tracker, Date.now(), 1000)).toBe('live');

    act(() => { vi.advanceTimersByTime(1000); });
    await flush();
    expect(result.current.data).toBe('first');
    expect(result.current.error).toBe('503');
    expect(pollPhase(result.current.tracker, Date.now(), 1000)).toBe('retrying');
  });

  it('a manual refresh during a poll joins it instead of racing it', async () => {
    let release: (v: string) => void = () => {};
    const fetcher = vi.fn(() => new Promise<string>((r) => { release = r; }));
    const { result } = renderHook(() => useLivePoll(fetcher, 1000));
    expect(fetcher).toHaveBeenCalledTimes(1);
    act(() => { void result.current.refresh(); void result.current.refresh(); });
    expect(fetcher).toHaveBeenCalledTimes(1);
    release('x');
    await flush();
    expect(result.current.data).toBe('x');
  });

  it('pausing keeps the data and says "paused"; resuming refreshes at once', async () => {
    const fetcher = vi.fn(() => Promise.resolve('d'));
    const { result, rerender } = renderHook(({ on }) => useLivePoll(fetcher, 1000, on), { initialProps: { on: true } });
    await flush();
    rerender({ on: false });
    expect(pollPhase(result.current.tracker, Date.now(), 1000)).toBe('paused');
    act(() => { vi.advanceTimersByTime(10_000); });
    expect(fetcher).toHaveBeenCalledTimes(1);
    rerender({ on: true });
    await flush();
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(pollPhase(result.current.tracker, Date.now(), 1000)).toBe('live');
  });
});

describe('AlertsTab (polled, honest freshness)', () => {
  const row = {
    id: 'a1', timestamp: new Date(0).toISOString(), event_type: 'ops.quota.breach',
    severity: 'critical', subject: 'tenant-1', outcome: 'emitted', endpoint_id: null, attempts: 1,
  };

  it('keeps the rows after a failed refresh and says they are not current', async () => {
    alertsRecent
      .mockResolvedValueOnce({ alerts: [row], total: 1, alerting_configured: true })
      .mockRejectedValue(new Error('server unavailable'));
    render(<AlertsTab />);
    await flush();
    expect(freshness()).toHaveTextContent('Alerts: live');

    act(() => { vi.advanceTimersByTime(ALERTS_POLL_MS); });
    await flush();
    expect(freshness()).toHaveTextContent('update failed — showing data from');
    expect(screen.getByText(/Refresh failed \(server unavailable\)/)).toBeInTheDocument();
    // The last good data is still in the table (jsdom lays out no virtual rows,
    // so check the row count the table exposes: header + 1 alert).
    expect(screen.getByRole('table')).toHaveAttribute('aria-rowcount', '2');
  });

  it('the pause button stops polling and the indicator says "paused"', async () => {
    alertsRecent.mockResolvedValue({ alerts: [row], total: 1, alerting_configured: true });
    render(<AlertsTab />);
    await flush();
    act(() => { screen.getByRole('button', { name: 'Pause auto-refresh' }).click(); });
    expect(freshness()).toHaveTextContent('paused — showing data from');
    const calls = alertsRecent.mock.calls.length;
    act(() => { vi.advanceTimersByTime(ALERTS_POLL_MS * 4); });
    expect(alertsRecent.mock.calls.length).toBe(calls);
    expect(screen.getByRole('button', { name: 'Resume auto-refresh' })).toBeInTheDocument();
  });
});
