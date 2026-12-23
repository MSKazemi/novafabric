import { describe, expect, it } from "vitest";

import { NovaFabricApiError, NovaFabricClient } from "../src/index.js";
import { jsonResponse, recordingFetch } from "./helpers.js";

const BASE = "https://nova.example.com/v0";
const page = () => jsonResponse({ items: [], next_cursor: null });

/** A server that never answers; like `fetch`, it rejects when aborted. */
const silent = ((_url: unknown, init?: RequestInit) =>
  new Promise<Response>((_resolve, reject) => {
    init?.signal?.addEventListener("abort", () => reject(init.signal?.reason));
  })) as typeof globalThis.fetch;

describe("timeout and abort", () => {
  it("answers as before within the deadline, and hands fetch a signal", async () => {
    let seen: AbortSignal | null | undefined;
    const nova = new NovaFabricClient({
      baseUrl: BASE,
      timeoutMs: 60_000,
      fetch: (async (_url: unknown, init?: RequestInit) => {
        seen = init?.signal;
        return page();
      }) as typeof globalThis.fetch,
    });

    const { data } = await nova.listCapsules();

    expect(data.items).toEqual([]);
    expect(seen?.aborted).toBe(false);
  });

  it("rejects with TimeoutError past the client deadline", async () => {
    const nova = new NovaFabricClient({ baseUrl: BASE, fetch: silent, timeoutMs: 5 });

    await expect(nova.listCapsules()).rejects.toMatchObject({ name: "TimeoutError" });
  });

  it("lets a call set its own deadline", async () => {
    const nova = new NovaFabricClient({ baseUrl: BASE, fetch: silent });

    await expect(nova.getCapsule("run-01H", { timeoutMs: 5 })).rejects.toMatchObject({
      name: "TimeoutError",
    });
  });

  it("rejects with the caller's reason when aborted in flight", async () => {
    const nova = new NovaFabricClient({ baseUrl: BASE, fetch: silent });
    const controller = new AbortController();
    const reason = new Error("caller gave up");

    const call = nova.getAsset("a", { signal: controller.signal });
    controller.abort(reason);

    await expect(call).rejects.toBe(reason);
  });

  it("sends nothing for an already aborted signal", async () => {
    const { fetchImpl, requests } = recordingFetch([]);
    const nova = new NovaFabricClient({ baseUrl: BASE, fetch: fetchImpl });

    await expect(
      nova.listAssets({}, { signal: AbortSignal.abort() }),
    ).rejects.toMatchObject({ name: "AbortError" });
    expect(requests).toEqual([]);
  });

  it("does not send once a slow token arrives after the deadline", async () => {
    const { fetchImpl, requests } = recordingFetch([page()]);
    let release: (token: string) => void = () => {};
    const nova = new NovaFabricClient({
      baseUrl: BASE,
      fetch: fetchImpl,
      token: () => new Promise<string>((resolve) => (release = resolve)),
    });

    await expect(nova.listCapsules({}, { timeoutMs: 5 })).rejects.toMatchObject({
      name: "TimeoutError",
    });
    release("tok");
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(requests).toEqual([]);
  });

  it("ends a wait between tries", async () => {
    const { fetchImpl, requests } = recordingFetch([
      jsonResponse(
        { error: { code: "server_busy", message: "busy" } },
        { status: 503, headers: { "x-nova-admission": "busy", "retry-after": "30" } },
      ),
    ]);
    const nova = new NovaFabricClient({ baseUrl: BASE, fetch: fetchImpl });

    await expect(nova.listCapsules({}, { timeoutMs: 20 })).rejects.toMatchObject({
      name: "TimeoutError",
    });
    expect(requests).toHaveLength(1);
  });

  it.each([0, -1, Number.NaN, Number.POSITIVE_INFINITY])(
    "refuses timeoutMs %s",
    async (timeoutMs) => {
      expect(() => new NovaFabricClient({ baseUrl: BASE, timeoutMs })).toThrow(TypeError);
      const nova = new NovaFabricClient({ baseUrl: BASE, fetch: silent });
      await expect(nova.listCapsules({}, { timeoutMs })).rejects.toThrow(TypeError);
    },
  );
});

describe("Retry-After on an error", () => {
  const streamBusy = (headers: Record<string, string>) =>
    jsonResponse(
      { error: { code: "stream_busy", message: "scores stream is busy" } },
      { status: 503, headers },
    );

  async function refusal(headers: Record<string, string>): Promise<NovaFabricApiError> {
    const { fetchImpl, requests } = recordingFetch([streamBusy(headers)]);
    const nova = new NovaFabricClient({ baseUrl: BASE, fetch: fetchImpl });
    const error = await nova.listCapsules().catch((e: unknown) => e);
    expect(requests).toHaveLength(1); // unmarked 503: not retried
    return error as NovaFabricApiError;
  }

  it("is exposed for 503 stream_busy, uncapped", async () => {
    expect(await refusal({ "retry-after": "120" })).toMatchObject({
      code: "stream_busy",
      retryAfter: 120,
    });
  });

  it("is undefined when absent or unreadable", async () => {
    expect((await refusal({})).retryAfter).toBeUndefined();
    expect((await refusal({ "retry-after": "soon" })).retryAfter).toBeUndefined();
  });
});
