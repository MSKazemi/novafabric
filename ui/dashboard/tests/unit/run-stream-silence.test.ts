/**
 * A run stream that stays open but stops delivering is treated as dropped.
 *
 * The server sends a named `heartbeat` event while it has no run to send (an SSE
 * comment is invisible to `EventSource`). Once a connection has delivered one, a
 * silence of RUN_STREAM_SILENCE_MS ends it: the wrapper takes the same path as an
 * error, so the next open is reported as a reconnect and the list is reloaded.
 * A server that never sends a heartbeat (an older one) is never judged by silence.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  RUN_STREAM_SILENCE_MS,
  openManagedRunStream,
  type RunStreamStatus,
} from '@/lib/api';

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  readyState = 0;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  closed = false;
  private named = new Map<string, Array<() => void>>();
  constructor(public url: string) { FakeEventSource.instances.push(this); }
  addEventListener(name: string, fn: () => void): void {
    this.named.set(name, [...(this.named.get(name) ?? []), fn]);
  }
  close(): void { this.closed = true; this.readyState = 2; }
  open(): void { this.readyState = 1; this.onopen?.(); }
  heartbeat(): void { for (const fn of this.named.get('heartbeat') ?? []) fn(); }
  message(data: string): void { this.onmessage?.({ data }); }
}

const last = () => FakeEventSource.instances[FakeEventSource.instances.length - 1];
const ticket = () => 'ticket-1';

describe('a silent run stream', () => {
  const realEventSource = globalThis.EventSource;

  beforeEach(() => {
    vi.useFakeTimers();
    FakeEventSource.instances = [];
    globalThis.EventSource = FakeEventSource as unknown as typeof EventSource;
  });

  afterEach(() => {
    vi.useRealTimers();
    globalThis.EventSource = realEventSource;
  });

  function open() {
    const statuses: RunStreamStatus[] = [];
    const runs: string[] = [];
    const handle = openManagedRunStream(
      (r) => runs.push(r.run_id), (_c, s) => statuses.push(s), { random: () => 1, ticket },
    );
    return { statuses, runs, handle };
  }

  it('is dropped and reconnected when it goes quiet after a heartbeat', () => {
    const { statuses, handle } = open();
    const first = last();
    first.open();
    first.heartbeat();
    vi.advanceTimersByTime(RUN_STREAM_SILENCE_MS - 1);
    expect(first.closed).toBe(false);

    vi.advanceTimersByTime(1);
    expect(first.closed).toBe(true);
    expect(statuses.at(-1)).toMatchObject({ connected: false });
    expect(statuses.at(-1)!.retryInMs).toBeGreaterThan(0);

    vi.advanceTimersByTime(statuses.at(-1)!.retryInMs!);
    expect(FakeEventSource.instances).toHaveLength(2);
    last().open();
    expect(statuses.at(-1)).toMatchObject({ connected: true, reconnected: true });
    handle.close();
  });

  it('stays open while heartbeats keep arriving', () => {
    const { handle } = open();
    const es = last();
    es.open();
    for (let i = 0; i < 10; i++) {
      es.heartbeat();
      vi.advanceTimersByTime(RUN_STREAM_SILENCE_MS - 1);
    }
    expect(es.closed).toBe(false);
    handle.close();
  });

  it('counts a run as a sign of life', () => {
    const { runs, handle } = open();
    const es = last();
    es.open();
    es.heartbeat();
    for (let i = 0; i < 5; i++) {
      vi.advanceTimersByTime(RUN_STREAM_SILENCE_MS - 1);
      es.message(JSON.stringify({ run_id: `r${i}` }));
    }
    expect(es.closed).toBe(false);
    expect(runs).toHaveLength(5);
    handle.close();
  });

  it('is never judged by silence when the server has sent no heartbeat', () => {
    const { handle } = open();
    const es = last();
    es.open();
    vi.advanceTimersByTime(60 * 60 * 1000);
    expect(es.closed).toBe(false);
    handle.close();
  });

  it('stops watching once closed', () => {
    const { statuses, handle } = open();
    const es = last();
    es.open();
    es.heartbeat();
    handle.close();
    const reports = statuses.length;
    vi.advanceTimersByTime(10 * RUN_STREAM_SILENCE_MS);
    expect(statuses).toHaveLength(reports);
    expect(FakeEventSource.instances).toHaveLength(1);
  });
});
