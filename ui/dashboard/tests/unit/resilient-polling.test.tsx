/**
 * Issue #282 — polling pauses while the tab is hidden or offline, resumes at
 * once when it is back, backs off (capped, jittered) after failures, never has
 * two requests in flight, and a failed refresh keeps the last good data while
 * saying it is not current. Fake timers throughout.
 */
import { act, render, renderHook, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { POLL_DEADLINE_MIN_MS, pollDeadlineMs, usePolling } from '@/lib/usePolling';
import { useLivePoll } from '@/lib/useLivePoll';
import { POLL_BACKOFF_MAX_MS, describePollFreshness, pollPhase } from '@/lib/pollFreshness';
import { ServeApiError } from '@/lib/api';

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

  it('keeps polling when the browser reports no network, and fires at once on `online`', () => {
    const fn = vi.fn();
    renderHook(() => usePolling(fn, 1000));
    act(() => { setOnline(false); });
    act(() => { vi.advanceTimersByTime(3000); });
    expect(fn).toHaveBeenCalledTimes(3);
    act(() => { setOnline(true); });
    expect(fn).toHaveBeenCalledTimes(4);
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

  it('a call that never settles counts as failed at the deadline, and polling goes on', async () => {
    const fn = vi.fn(() => new Promise<void>(() => {}));
    renderHook(() => usePolling(fn, 1000, true, { random: () => 1 }));
    act(() => { vi.advanceTimersByTime(1000); });
    expect(fn).toHaveBeenCalledTimes(1);
    act(() => { vi.advanceTimersByTime(pollDeadlineMs(1000) - 1); });
    await flush();
    expect(fn).toHaveBeenCalledTimes(1);
    act(() => { vi.advanceTimersByTime(1); }); // deadline: failure 1 → next in 2 s
    await flush();
    act(() => { vi.advanceTimersByTime(2000); });
    expect(fn).toHaveBeenCalledTimes(2);
    // Second hang: failure 2 → next in 4 s.
    act(() => { vi.advanceTimersByTime(pollDeadlineMs(1000)); });
    await flush();
    act(() => { vi.advanceTimersByTime(3999); });
    expect(fn).toHaveBeenCalledTimes(2);
    act(() => { vi.advanceTimersByTime(1); });
    expect(fn).toHaveBeenCalledTimes(3);
  });

  it('the deadline is the interval, but never under 30 s', () => {
    expect(pollDeadlineMs(1000)).toBe(POLL_DEADLINE_MIN_MS);
    expect(pollDeadlineMs(120_000)).toBe(120_000);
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

  it('a poll tick during an attempt joins it; never two poll requests in flight', async () => {
    let release: (v: string) => void = () => {};
    const fetcher = vi.fn(() => new Promise<string>((r) => { release = r; }));
    const { result } = renderHook(() => useLivePoll(fetcher, 1000));
    expect(fetcher).toHaveBeenCalledTimes(1);
    act(() => { vi.advanceTimersByTime(5000); setHidden(true); setHidden(false); });
    expect(fetcher).toHaveBeenCalledTimes(1);
    release('x');
    await flush();
    expect(result.current.data).toBe('x');
  });

  it('a manual refresh ("Retry now") starts a fresh attempt; the older answer is ignored', async () => {
    const resolvers: ((v: string) => void)[] = [];
    const signals: AbortSignal[] = [];
    const fetcher = vi.fn((signal: AbortSignal) => {
      signals.push(signal);
      return new Promise<string>((r) => { resolvers.push(r); });
    });
    const { result } = renderHook(() => useLivePoll(fetcher, 1000));
    expect(fetcher).toHaveBeenCalledTimes(1);
    act(() => { void result.current.refresh(); });
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(signals[0].aborted).toBe(true);
    resolvers[1]('new');
    await flush();
    expect(result.current.data).toBe('new');
    resolvers[0]('old'); // late answer from the superseded attempt
    await flush();
    expect(result.current.data).toBe('new');
  });

  it('an attempt that never answers fails at the deadline, and polling goes on', async () => {
    const signals: AbortSignal[] = [];
    let n = 0;
    const fetcher = vi.fn((signal: AbortSignal) => {
      signals.push(signal);
      // First load answers; every later attempt hangs forever.
      return ++n === 1 ? Promise.resolve('first') : new Promise<string>(() => {});
    });
    const { result } = renderHook(() => useLivePoll(fetcher, 1000, true, { random: () => 1 }));
    await flush();
    act(() => { vi.advanceTimersByTime(1000); }); // poll 2 starts and hangs
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(result.current.tracker.inFlight).toBe(true);

    act(() => { vi.advanceTimersByTime(pollDeadlineMs(1000)); });
    await flush();
    expect(signals[1].aborted).toBe(true);
    expect(result.current.tracker.inFlight).toBe(false);
    expect(result.current.tracker.failures).toBe(1);
    expect(result.current.error).toBe(`no answer within ${POLL_DEADLINE_MIN_MS / 1000} s`);
    expect(result.current.data).toBe('first');
    expect(pollPhase(result.current.tracker, Date.now(), 1000)).toBe('retrying');

    // Backoff applies (1 failure → 2 s at random() = 1), then the next attempt starts.
    act(() => { vi.advanceTimersByTime(1999); });
    expect(fetcher).toHaveBeenCalledTimes(2);
    act(() => { vi.advanceTimersByTime(1); });
    expect(fetcher).toHaveBeenCalledTimes(3);

    // "Retry now" during a hung attempt starts a fresh one instead of joining it.
    act(() => { void result.current.refresh(); });
    expect(fetcher).toHaveBeenCalledTimes(4);
  });

  it('a 403 clears the data it held and says access was refused; a later success restores it', async () => {
    let n = 0;
    const fetcher = vi.fn(() => {
      n += 1;
      if (n === 1) return Promise.resolve('secret rows');
      if (n === 2) return Promise.reject(new ServeApiError(403, "scope 'read' required; credential holds 'audit'"));
      return Promise.resolve('allowed again');
    });
    const { result } = renderHook(() => useLivePoll(fetcher, 1000, true, { random: () => 0 }));
    await flush();
    expect(result.current.data).toBe('secret rows');
    expect(result.current.refusal).toBeNull();

    act(() => { vi.advanceTimersByTime(1000); });
    await flush();
    expect(result.current.data).toBeNull();
    expect(result.current.refusal).toBe("scope 'read' required; credential holds 'audit'");
    expect(result.current.error).toBe("scope 'read' required; credential holds 'audit'");
    const phase = pollPhase(result.current.tracker, Date.now(), 1000);
    expect(phase).toBe('refused');
    // No "showing data from HH:MM": nothing is shown any more.
    expect(result.current.tracker.lastSuccessAt).toBeNull();
    expect(describePollFreshness(phase, result.current.tracker.lastSuccessAt, Date.now(), 1000).label)
      .toBe('access refused — nothing shown');

    // Polling goes on (with backoff); a success clears the refusal.
    act(() => { vi.advanceTimersByTime(2000); });
    await flush();
    expect(result.current.data).toBe('allowed again');
    expect(result.current.refusal).toBeNull();
    expect(pollPhase(result.current.tracker, Date.now(), 1000)).toBe('live');
  });

  it('a network error after a 403 is reported as a network error, not as a refusal', async () => {
    let n = 0;
    const fetcher = vi.fn(() => {
      n += 1;
      if (n === 1) return Promise.resolve('secret rows');
      if (n === 2) return Promise.reject(new ServeApiError(403, 'forbidden'));
      return Promise.reject(new TypeError('Failed to fetch'));
    });
    const { result } = renderHook(() => useLivePoll(fetcher, 1000, true, { random: () => 0 }));
    await flush();
    act(() => { vi.advanceTimersByTime(1000); });
    await flush();
    expect(result.current.refusal).toBe('forbidden');
    expect(pollPhase(result.current.tracker, Date.now(), 1000)).toBe('refused');

    act(() => { vi.advanceTimersByTime(2000); });
    await flush();
    expect(fetcher).toHaveBeenCalledTimes(3);
    expect(result.current.refusal).toBeNull();
    expect(result.current.error).toBe('Failed to fetch');
    // The refused rows stay cleared; the phase is the ordinary retrying one.
    expect(result.current.data).toBeNull();
    const phase = pollPhase(result.current.tracker, Date.now(), 1000);
    expect(phase).toBe('retrying');
    expect(describePollFreshness(phase, result.current.tracker.lastSuccessAt, Date.now(), 1000).label)
      .toBe('update failed — no data loaded yet');
  });

  it('network errors, timeouts and 5xx keep the stale data; only 403 clears it', async () => {
    for (const err of [new TypeError('Failed to fetch'), new ServeApiError(503, 'unavailable'), new ServeApiError(500, 'boom')]) {
      let n = 0;
      const fetcher = vi.fn(() => (++n === 1 ? Promise.resolve('kept') : Promise.reject(err)));
      const { result, unmount } = renderHook(() => useLivePoll(fetcher, 1000, true, { random: () => 0 }));
      await flush();
      act(() => { vi.advanceTimersByTime(1000); });
      await flush();
      expect(result.current.data, String(err)).toBe('kept');
      expect(result.current.refusal).toBeNull();
      expect(pollPhase(result.current.tracker, Date.now(), 1000)).toBe('retrying');
      unmount();
    }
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
    expect(screen.getByRole('alert')).toHaveTextContent(/Stale: could not refresh alerts.*server unavailable/);
    // The last good data is still in the table (jsdom lays out no virtual rows,
    // so check the row count the table exposes: header + 1 alert).
    expect(screen.getByRole('table')).toHaveAttribute('aria-rowcount', '2');
  });

  it('a refresh that never answers ends as "update failed", not stuck on "refreshing…"', async () => {
    alertsRecent
      .mockResolvedValueOnce({ alerts: [row], total: 1, alerting_configured: true })
      .mockImplementation(() => new Promise(() => {}));
    render(<AlertsTab />);
    await flush();
    expect(freshness()).toHaveTextContent('Alerts: live');
    act(() => { vi.advanceTimersByTime(ALERTS_POLL_MS); });
    await flush();
    act(() => { vi.advanceTimersByTime(pollDeadlineMs(ALERTS_POLL_MS)); });
    await flush();
    expect(freshness()).toHaveTextContent('update failed — showing data from');
    expect(screen.getByRole('alert')).toHaveTextContent(/Stale: could not refresh alerts.*no answer within 30 s/);
    const calls = alertsRecent.mock.calls.length;
    act(() => { screen.getByRole('button', { name: 'Retry loading alerts' }).click(); });
    expect(alertsRecent.mock.calls.length).toBe(calls + 1);
  });

  it('a 403 clears the rows and shows the refusal instead of stale data', async () => {
    alertsRecent
      .mockResolvedValueOnce({ alerts: [row], total: 1, alerting_configured: true })
      .mockRejectedValue(new ServeApiError(403, "scope 'read' required; credential holds 'audit'"));
    render(<AlertsTab />);
    await flush();
    expect(screen.getByRole('table')).toHaveAttribute('aria-rowcount', '2');

    act(() => { vi.advanceTimersByTime(ALERTS_POLL_MS); });
    await flush();
    expect(freshness()).toHaveTextContent('access refused — nothing shown');
    expect(screen.getByText(/Access refused \(scope 'read' required; credential holds 'audit'\)/)).toBeInTheDocument();
    // Not the "rows below are from the last successful refresh" notice: there are no rows.
    expect(screen.queryByText(/rows below are from the last successful refresh/)).not.toBeInTheDocument();
    expect(screen.queryByText('recent alerts')).not.toBeInTheDocument();
  });

  it('a network error after a 403 does not tell the user to fetch a new token', async () => {
    alertsRecent
      .mockResolvedValueOnce({ alerts: [row], total: 1, alerting_configured: true })
      .mockRejectedValueOnce(new ServeApiError(403, 'forbidden'))
      .mockRejectedValue(new TypeError('Failed to fetch'));
    render(<AlertsTab />);
    await flush();
    act(() => { vi.advanceTimersByTime(ALERTS_POLL_MS); });
    await flush();
    expect(screen.getByText(/Access refused \(forbidden\)/)).toBeInTheDocument();

    act(() => { vi.advanceTimersByTime(ALERTS_POLL_MS * 2); });
    await flush();
    expect(alertsRecent.mock.calls.length).toBeGreaterThanOrEqual(3);
    expect(freshness()).toHaveTextContent('update failed — no data loaded yet');
    expect(screen.queryByText(/Access refused/)).not.toBeInTheDocument();
    expect(screen.queryByText(/token whose scope/)).not.toBeInTheDocument();
    expect(screen.getByText(/Failed to fetch/)).toBeInTheDocument();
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
