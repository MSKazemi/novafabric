/**
 * The dashboard talks to its own server, which may be on loopback of a machine
 * with no other network. `navigator.onLine === false` there, so it gates no
 * request, poll or stream and labels nothing: only the server's answers do.
 */
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { openManagedRunStream, type RunStreamStatus } from '@/lib/api';
import { OFFLINE_AFTER_MS, livePhase } from '@/lib/freshness';
import { pollPhase } from '@/lib/pollFreshness';
import { useLivePoll } from '@/lib/useLivePoll';
import { useLiveTracker } from '@/lib/useLiveTracker';
import { usePolling } from '@/lib/usePolling';

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  constructor(public url: string) { FakeEventSource.instances.push(this); }
  close(): void {}
}

const ticket = () => 'ticket-1';
const flush = () => act(async () => { await vi.advanceTimersByTimeAsync(0); });

function setOnLine(value: boolean) {
  for (const nav of new Set([window.navigator, globalThis.navigator])) {
    Object.defineProperty(nav, 'onLine', { configurable: true, get: () => value });
  }
}

describe('a machine with only loopback', () => {
  const realEventSource = globalThis.EventSource;

  beforeEach(() => {
    vi.useFakeTimers();
    FakeEventSource.instances = [];
    globalThis.EventSource = FakeEventSource as unknown as typeof EventSource;
    setOnLine(false);
  });

  afterEach(() => {
    vi.useRealTimers();
    globalThis.EventSource = realEventSource;
    setOnLine(true);
  });

  it('polls', async () => {
    const fn = vi.fn();
    renderHook(() => usePolling(fn, 1000));
    window.dispatchEvent(new Event('offline'));
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(fn).toHaveBeenCalledTimes(3);
  });

  it('loads data and reads live', async () => {
    const { result } = renderHook(() => useLivePoll(async () => 'rows', 1000));
    window.dispatchEvent(new Event('offline'));
    await flush();
    expect(result.current.data).toBe('rows');
    expect(pollPhase(result.current.tracker, Date.now(), 1000)).toBe('live');
  });

  it('opens the stream and reads live', async () => {
    const { result } = renderHook(() => useLiveTracker());
    const h = openManagedRunStream(() => {}, undefined, { ticket });
    expect(FakeEventSource.instances).toHaveLength(1);
    act(() => {
      window.dispatchEvent(new Event('offline'));
      result.current[1]({ type: 'synced', at: Date.now() });
      result.current[1]({ type: 'stream-open', at: Date.now() });
    });
    expect(livePhase(result.current[0], Date.now())).toBe('live');
    h.close();
  });

  it('still says an unreachable server is unreachable, and retries with a bounded backoff', async () => {
    const { result } = renderHook(() => useLiveTracker());
    const statuses: RunStreamStatus[] = [];
    const h = openManagedRunStream(() => {}, (connected, s) => {
      statuses.push(s);
      if (!connected) result.current[1]({ type: 'stream-down', at: Date.now() });
    }, { ticket, random: () => 1, probe: async () => null });
    act(() => { FakeEventSource.instances[0].onerror?.(); });
    expect(livePhase(result.current[0], Date.now())).toBe('reconnecting');
    for (let elapsed = 0; elapsed < 10 * 60_000; elapsed += 1000) {
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      FakeEventSource.instances.at(-1)?.onerror?.();
    }
    expect(livePhase(result.current[0], Date.now() + OFFLINE_AFTER_MS)).toBe('offline');
    expect(FakeEventSource.instances.length).toBeGreaterThan(15);
    expect(FakeEventSource.instances.length).toBeLessThan(30);
    expect(statuses.at(-1)?.retryInMs).toBeLessThanOrEqual(30_000);
    h.close();
  });

  it('backs off a failing poll', async () => {
    const fetcher = vi.fn(async (): Promise<string> => { throw new Error('unreachable'); });
    const { result } = renderHook(() => useLivePoll(fetcher, 1000));
    await act(async () => { await vi.advanceTimersByTimeAsync(10 * 60_000); });
    expect(pollPhase(result.current.tracker, Date.now(), 1000)).toBe('retrying');
    expect(fetcher.mock.calls.length).toBeGreaterThan(1);
    expect(fetcher.mock.calls.length).toBeLessThan(30);
  });
});
