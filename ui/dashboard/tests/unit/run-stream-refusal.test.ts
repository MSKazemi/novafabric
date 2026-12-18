/**
 * Issue #282 — the run stream's handshake can be refused (HTTP 403), but
 * `EventSource` reports every failure as a bare `error` with no status. After a
 * handshake that never opened, the stream asks the same URL once with `fetch`
 * (token in the header) and reports a 403 as `refused`, so the Runs list can
 * drop what it shows. Retrying is not held up and goes on with backoff.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  getConnection,
  onAuthChange,
  openManagedRunStream,
  probeRunStreamRefusal,
  setConnection,
  type RunStreamStatus,
} from '@/lib/api';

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
/** Let the injected probe's promise settle (fake timers stay where they are). */
const flush = async () => { for (let i = 0; i < 5; i++) await Promise.resolve(); };
const REASON = "scope 'read' required for GET /api/runs/stream; credential holds no recognised scope";

describe('openManagedRunStream: a refused handshake', () => {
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

  it('reports the refusal, keeps retrying, and clears it when the stream opens', async () => {
    const statuses: RunStreamStatus[] = [];
    const probe = vi.fn(async () => REASON);
    const h = openManagedRunStream(() => {}, (_c, s) => statuses.push(s), { random: () => 1, probe, ticket });

    last().fail(); // the handshake never opened
    expect(statuses.at(-1)).toMatchObject({ connected: false, retryInMs: 1000, refused: null });
    await flush();
    expect(statuses.at(-1)?.refused).toBe(REASON);
    expect(statuses.at(-1)).toMatchObject({ connected: false, retryInMs: 1000 });
    expect(probe).toHaveBeenCalledTimes(1);

    // Backoff goes on; the refusal stays reported, and a known refusal is not
    // asked about again (each refused probe is one more audited denial).
    vi.advanceTimersByTime(1000);
    expect(FakeEventSource.instances).toHaveLength(2);
    last().fail();
    expect(statuses.at(-1)).toMatchObject({ retryInMs: 2000, refused: REASON });
    await flush();
    expect(probe).toHaveBeenCalledTimes(1);

    vi.advanceTimersByTime(2000);
    last().open();
    expect(statuses.at(-1)).toMatchObject({ connected: true, reconnected: true, refused: null });
    h.close();
  });

  it('probes at most once per refusal episode: again only after an open has cleared it', async () => {
    const statuses: RunStreamStatus[] = [];
    const probe = vi.fn(async () => REASON);
    const h = openManagedRunStream(() => {}, (_c, s) => statuses.push(s), { random: () => 1, probe, ticket });
    for (let i = 0; i < 6; i++) {
      last().fail();
      await flush();
      vi.advanceTimersByTime(30_000);
    }
    expect(probe).toHaveBeenCalledTimes(1);
    expect(statuses.at(-1)?.refused).toBe(REASON);

    last().open(); // the scope came back
    expect(statuses.at(-1)?.refused).toBeNull();
    last().fail(); // a drop after an open: not probed
    await flush();
    expect(probe).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(30_000);
    last().fail(); // a new handshake fails: a new episode may be probed
    await flush();
    expect(probe).toHaveBeenCalledTimes(2);
    h.close();
  });

  it('a probe that finds no 403 reports nothing new and leaves later failures probe-able', async () => {
    const statuses: RunStreamStatus[] = [];
    const probe = vi.fn(async () => null);
    const h = openManagedRunStream(() => {}, (_c, s) => statuses.push(s), { random: () => 1, probe, ticket });
    last().fail();
    const before = statuses.length;
    await flush();
    expect(statuses).toHaveLength(before);
    vi.advanceTimersByTime(1000);
    last().fail();
    await flush();
    expect(probe).toHaveBeenCalledTimes(2);
    expect(statuses.at(-1)?.refused).toBeNull();
    h.close();
  });

  it('aborts a probe in flight on close() and when a newer handshake starts', async () => {
    const signals: AbortSignal[] = [];
    const probe = vi.fn((signal: AbortSignal) => {
      signals.push(signal);
      return new Promise<string | null>(() => {});
    });
    const h = openManagedRunStream(() => {}, () => {}, { random: () => 1, probe, ticket });
    last().fail();
    expect(signals[0].aborted).toBe(false);
    vi.advanceTimersByTime(1000); // the next handshake starts
    expect(signals[0].aborted).toBe(true);
    last().fail();
    expect(signals[1].aborted).toBe(false);
    h.close();
    expect(signals[1].aborted).toBe(true);
  });

  it('does not probe after a drop of an open stream (the next ticket request says why)', async () => {
    const probe = vi.fn(async () => REASON);
    const h = openManagedRunStream(() => {}, () => {}, { random: () => 1, probe, ticket });
    last().open();
    last().fail();
    await flush();
    expect(probe).not.toHaveBeenCalled();
    h.close();
  });

  it('ignores a probe answer that arrives after close() or after a newer handshake', async () => {
    const statuses: RunStreamStatus[] = [];
    let answer!: (v: string | null) => void;
    const probe = vi.fn(() => new Promise<string | null>((res) => { answer = res; }));
    const h = openManagedRunStream(() => {}, (_c, s) => statuses.push(s), { random: () => 1, probe, ticket });
    last().fail();
    vi.advanceTimersByTime(1000); // the next handshake starts before the probe answers
    const before = statuses.length;
    answer(REASON);
    await flush();
    expect(statuses).toHaveLength(before);
    h.close();
  });
});

describe('probeRunStreamRefusal', () => {
  const TOKEN = 'tok-probe-282';
  const BASE = 'http://127.0.0.1:4321';
  afterEach(() => {
    vi.unstubAllGlobals();
    localStorage.clear();
  });

  it('asks the stream URL with the token in the header, never the URL', async () => {
    setConnection(TOKEN, BASE);
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      return new Response(JSON.stringify({ detail: REASON }), { status: 403 });
    }));
    expect(await probeRunStreamRefusal()).toBe(REASON);
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe(`${BASE}/api/runs/stream`);
    expect(calls[0].url).not.toContain(TOKEN);
    expect(new Headers(calls[0].init?.headers).get('authorization')).toBe(`Bearer ${TOKEN}`);
  });

  it('a 401 ends the session like every other request', async () => {
    setConnection(TOKEN, BASE);
    const changed = vi.fn();
    const off = onAuthChange(changed);
    try {
      vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 401 })));
      expect(await probeRunStreamRefusal()).toBeNull();
      expect(changed).toHaveBeenCalledTimes(1);
      expect(getConnection().token).toBeNull();
    } finally {
      off();
    }
  });

  it('a 403 does not end the session', async () => {
    setConnection(TOKEN, BASE);
    const changed = vi.fn();
    const off = onAuthChange(changed);
    try {
      vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: REASON }), { status: 403 })));
      expect(await probeRunStreamRefusal()).toBe(REASON);
      expect(changed).not.toHaveBeenCalled();
      expect(getConnection().token).toBe(TOKEN);
    } finally {
      off();
    }
  });

  it('an abort from the caller cancels the request', async () => {
    setConnection(TOKEN, BASE);
    let seen: AbortSignal | undefined;
    vi.stubGlobal('fetch', vi.fn((_u: string, init?: RequestInit) => {
      seen = init?.signal ?? undefined;
      return new Promise((_res, rej) => {
        init?.signal?.addEventListener('abort', () => rej(new DOMException('aborted', 'AbortError')));
      });
    }));
    const outer = new AbortController();
    const p = probeRunStreamRefusal(60_000, outer.signal);
    outer.abort();
    expect(await p).toBeNull();
    expect(seen?.aborted).toBe(true);
    const f = vi.fn();
    vi.stubGlobal('fetch', f);
    expect(await probeRunStreamRefusal(60_000, outer.signal)).toBeNull(); // already aborted: no request
    expect(f).not.toHaveBeenCalled();
  });

  it('an open stream, a 5xx or no answer are not refusals; an open stream is cancelled', async () => {
    setConnection(TOKEN, BASE);
    let signal: AbortSignal | undefined;
    vi.stubGlobal('fetch', vi.fn(async (_u: string, init?: RequestInit) => {
      signal = init?.signal ?? undefined;
      return new Response(': connected\n\n', { status: 200 });
    }));
    expect(await probeRunStreamRefusal()).toBeNull();
    expect(signal?.aborted).toBe(true);

    for (const status of [500, 503]) {
      vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status })));
      expect(await probeRunStreamRefusal()).toBeNull();
    }
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
    expect(await probeRunStreamRefusal()).toBeNull();
  });

  it('a 403 without a JSON body still reports the status line', async () => {
    setConnection(TOKEN, BASE);
    vi.stubGlobal('fetch', vi.fn(async () => new Response('nope', { status: 403, statusText: 'Forbidden' })));
    expect(await probeRunStreamRefusal()).toBe('403 Forbidden');
  });

  it('gives up after its timeout', async () => {
    vi.useFakeTimers();
    try {
      setConnection(TOKEN, BASE);
      vi.stubGlobal('fetch', vi.fn((_u: string, init?: RequestInit) => new Promise((_res, rej) => {
        init?.signal?.addEventListener('abort', () => rej(new DOMException('aborted', 'AbortError')));
      })));
      const p = probeRunStreamRefusal(5000);
      vi.advanceTimersByTime(5000);
      expect(await p).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('makes no request without a token', async () => {
    const f = vi.fn();
    vi.stubGlobal('fetch', f);
    expect(await probeRunStreamRefusal()).toBeNull();
    expect(f).not.toHaveBeenCalled();
  });
});
