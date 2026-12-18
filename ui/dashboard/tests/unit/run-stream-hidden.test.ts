/**
 * Issue #282 — a background tab does not keep retrying a dead run stream:
 * reconnect attempts wait until the tab is visible again, then resume with a
 * jittered delay. A healthy connection is left open while hidden.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { RUN_STREAM_BACKOFF, openManagedRunStream, type RunStreamStatus } from '@/lib/api';

const ticket = () => 'ticket-1';

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  closed = false;
  constructor(public url: string) { FakeEventSource.instances.push(this); }
  close(): void { this.closed = true; }
  open(): void { this.onopen?.(); }
  fail(): void { this.onerror?.(); }
}

const last = () => FakeEventSource.instances[FakeEventSource.instances.length - 1];

function setHidden(value: boolean) {
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => value });
  document.dispatchEvent(new Event('visibilitychange'));
}

describe('openManagedRunStream while the tab is hidden', () => {
  const realEventSource = globalThis.EventSource;

  beforeEach(() => {
    vi.useFakeTimers();
    FakeEventSource.instances = [];
    globalThis.EventSource = FakeEventSource as unknown as typeof EventSource;
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
  });

  afterEach(() => {
    vi.useRealTimers();
    globalThis.EventSource = realEventSource;
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
  });

  it('does not retry while hidden, and resumes once visible', () => {
    const statuses: RunStreamStatus[] = [];
    const h = openManagedRunStream(() => {}, (_c, s) => statuses.push(s), { random: () => 1, ticket });
    last().open();
    setHidden(true);
    last().fail();
    expect(statuses[statuses.length - 1]).toMatchObject({
      connected: false, waitingForVisible: true, retryInMs: null,
    });
    vi.advanceTimersByTime(10 * RUN_STREAM_BACKOFF.maxMs);
    expect(FakeEventSource.instances).toHaveLength(1);

    setHidden(false);
    const s = statuses[statuses.length - 1];
    expect(s.waitingForVisible).toBe(false);
    expect(s.retryInMs).toBe(RUN_STREAM_BACKOFF.baseMs);
    vi.advanceTimersByTime(RUN_STREAM_BACKOFF.baseMs);
    expect(FakeEventSource.instances).toHaveLength(2);
    h.close();
  });

  it('a retry timer that fires while hidden waits instead of connecting', () => {
    const h = openManagedRunStream(() => {}, undefined, { random: () => 1, ticket });
    last().fail(); // retry scheduled while visible
    setHidden(true);
    vi.advanceTimersByTime(RUN_STREAM_BACKOFF.maxMs);
    expect(FakeEventSource.instances).toHaveLength(1);
    setHidden(false);
    vi.advanceTimersByTime(RUN_STREAM_BACKOFF.baseMs);
    expect(FakeEventSource.instances).toHaveLength(2);
    h.close();
  });

  it('leaves a healthy connection open while hidden', () => {
    const h = openManagedRunStream(() => {}, undefined, { ticket });
    last().open();
    setHidden(true);
    vi.advanceTimersByTime(60_000);
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(last().closed).toBe(false);
    h.close();
  });

  it('close() stops listening for visibility changes', () => {
    const h = openManagedRunStream(() => {}, undefined, { random: () => 1, ticket });
    setHidden(true);
    last().fail();
    h.close();
    setHidden(false);
    vi.advanceTimersByTime(10 * RUN_STREAM_BACKOFF.maxMs);
    expect(FakeEventSource.instances).toHaveLength(1);
  });
});
