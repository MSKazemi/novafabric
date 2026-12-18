/**
 * A stream address that carries a single-use ticket is asked for again before
 * every connection.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TDPClient } from "../../src/tdp/client.js";

class FakeSocket {
  static OPEN = 1;
  static all: FakeSocket[] = [];
  readyState = 1;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public url: string) {
    FakeSocket.all.push(this);
  }
  send(): void {}
  close(): void {}
}

class FakeSource {
  static all: FakeSource[] = [];
  closed = false;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public url: string) {
    FakeSource.all.push(this);
  }
  close(): void {
    this.closed = true;
  }
}

function numbered(prefix: string): () => Promise<string> {
  let n = 0;
  return async () => `${prefix}?ticket=${++n}`;
}

describe("TDPClient with a fresh address per connection", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    FakeSocket.all = [];
    FakeSource.all = [];
    vi.stubGlobal("WebSocket", FakeSocket);
    vi.stubGlobal("EventSource", FakeSource);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("asks again for each reconnect, on both transports", async () => {
    const client = new TDPClient();
    client.connect(numbered("ws://h/topology/stream"), numbered("http://h/metrics/stream"));
    await vi.advanceTimersByTimeAsync(0);
    FakeSocket.all[0].onclose?.();
    FakeSource.all[0].onerror?.();
    await vi.advanceTimersByTimeAsync(1_000);

    expect(FakeSocket.all.map((s) => s.url)).toEqual([
      "ws://h/topology/stream?ticket=1",
      "ws://h/topology/stream?ticket=2",
    ]);
    expect(FakeSource.all.map((s) => s.url)).toEqual([
      "http://h/metrics/stream?ticket=1",
      "http://h/metrics/stream?ticket=2",
    ]);
    expect(FakeSource.all[0].closed).toBe(true);
    client.disconnect();
  });

  it("retries with a growing delay when no address can be had", async () => {
    const source = vi.fn(async (): Promise<string> => {
      throw new Error("refused");
    });
    const client = new TDPClient();
    client.connect(source, "http://h/metrics/stream");
    await vi.advanceTimersByTimeAsync(60_000);
    expect(FakeSocket.all).toHaveLength(0);
    expect(source.mock.calls.length).toBeGreaterThan(2);
    expect(source.mock.calls.length).toBeLessThan(20);
    client.disconnect();
  });

  it("opens nothing for an address that arrives after disconnect", async () => {
    const client = new TDPClient();
    client.connect(numbered("ws://h/topology/stream"), numbered("http://h/metrics/stream"));
    client.disconnect();
    await vi.advanceTimersByTimeAsync(20_000);
    expect(FakeSocket.all).toHaveLength(0);
    expect(FakeSource.all).toHaveLength(0);
  });
});
