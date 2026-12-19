/**
 * A request the server turned away before running it is sent again. `nova server`
 * marks such a 503 with `X-Nova-Admission: busy`; without the mark the SDK cannot
 * know whether a POST had an effect, and leaves it alone.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  NovaFabricApiError,
  NovaFabricClient,
  ServerBusyError,
  type NovaFabricClientOptions,
  type ScoreSubmission,
} from "../src/index.js";
import { jsonResponse, recordingFetch } from "./helpers.js";

const BASE = "https://nova.example.com/v0";
const SCORE: ScoreSubmission = {
  name: "faithfulness",
  value: 0.92,
  value_type: "numeric",
  source: "judge",
  evaluator_id: "eval-01H",
  subject: `sha256:${"a".repeat(64)}`,
  subject_kind: "capsule",
  eval_card_digest: `sha256:${"a".repeat(64)}`,
};

function busy(
  init: { retryAfter?: string | null; status?: number; mark?: string | null } = {},
): Response {
  const { retryAfter = "5", status = 503, mark = "busy" } = init;
  const headers: Record<string, string> = {};
  if (retryAfter !== null) headers["retry-after"] = retryAfter;
  if (mark !== null) headers["x-nova-admission"] = mark;
  return jsonResponse(
    { error: { code: "server_busy", message: "busy", details: {} } },
    { status, headers },
  );
}

const stored = () =>
  jsonResponse(
    { score: {}, idempotent_replay: false, config_bound: true },
    { status: 201 },
  );

function client(
  responses: Response[],
  options: Partial<NovaFabricClientOptions> = {},
) {
  const { fetchImpl, requests } = recordingFetch(responses);
  return {
    nova: new NovaFabricClient({ baseUrl: BASE, fetch: fetchImpl, ...options }),
    requests,
  };
}

/** Milliseconds the client asked to wait; no test really waits. */
let waits: number[];

beforeEach(() => {
  waits = [];
  vi.spyOn(Math, "random").mockReturnValue(0.5);
  vi.spyOn(globalThis, "setTimeout").mockImplementation(((
    done: () => void,
    ms: number,
  ) => {
    waits.push(ms);
    done();
    return 0;
  }) as unknown as typeof setTimeout);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("a POST refused before it ran", () => {
  it("is sent again unchanged after Retry-After plus jitter", async () => {
    const refused = busy();
    const { nova, requests } = client([refused, stored()], { token: "tok" });

    const { meta } = await nova.submitScore("run-01H", SCORE);

    expect(meta.status).toBe(201);
    expect(waits).toEqual([5250]);
    expect(requests.map((r) => r.body)).toEqual([
      JSON.stringify(SCORE),
      JSON.stringify(SCORE),
    ]);
    expect(requests[1]!.headers.get("authorization")).toBe("Bearer tok");
    expect(refused.bodyUsed).toBe(true); // an unread body holds its connection
  });

  it("is sent again for an evidence export too", async () => {
    const { nova, requests } = client([
      busy(),
      jsonResponse({ bundle_id: "b-1" }, { status: 202 }),
    ]);

    const { data } = await nova.exportEvidence({
      run_id: "run-01H",
      allow_unsafe_skips: false,
    });

    expect(data.bundle_id).toBe("b-1");
    expect(requests).toHaveLength(2);
  });

  it("is tried three times, then raises a named error", async () => {
    const { nova, requests } = client([busy(), busy(), busy()], {
      busyMaxAttempts: 10,
    });

    const error = await nova.submitScore("run-01H", SCORE).catch((e: unknown) => e);

    expect(requests).toHaveLength(3);
    expect(waits).toEqual([5250, 5500]);
    expect(error).toBeInstanceOf(ServerBusyError);
    expect(error).toBeInstanceOf(NovaFabricApiError);
    expect(error).toMatchObject({
      name: "ServerBusyError",
      status: 503,
      code: "server_busy",
      attempts: 3,
      retryAfter: 5,
    });
  });

  it.each([1, 0, Number.NaN])("is not sent again with busyMaxAttempts %s", async (n) => {
    const { nova, requests } = client([busy()], { busyMaxAttempts: n });

    const error = await nova.submitScore("run-01H", SCORE).catch((e: unknown) => e);

    expect(error).toMatchObject({ name: "ServerBusyError", attempts: 1 });
    expect(requests).toHaveLength(1);
    expect(waits).toEqual([]);
  });
});

describe("anything else is left alone", () => {
  it.each([
    ["no mark", { mark: null }],
    ["another mark", { mark: "overloaded" }],
    ["429", { status: 429 }],
    ["502", { status: 502 }],
    ["500", { status: 500 }],
  ])("%s", async (_name, init) => {
    const { nova, requests } = client([busy(init)]);

    const error = await nova.submitScore("run-01H", SCORE).catch((e: unknown) => e);

    expect(error).toBeInstanceOf(NovaFabricApiError);
    expect(error).not.toBeInstanceOf(ServerBusyError);
    expect(requests).toHaveLength(1);
    expect(waits).toEqual([]);
  });

  it("a request that never got an answer", async () => {
    let calls = 0;
    const nova = new NovaFabricClient({
      baseUrl: BASE,
      fetch: async () => {
        calls += 1;
        throw new TypeError("fetch failed");
      },
    });

    await expect(nova.submitScore("run-01H", SCORE)).rejects.toThrow("fetch failed");
    expect(calls).toBe(1);
  });

  it("a GET with an unmarked 503, as before", async () => {
    const { nova, requests } = client([busy({ mark: null })]);

    await expect(nova.listCapsules()).rejects.toThrow(NovaFabricApiError);
    expect(requests).toHaveLength(1);
  });
});

describe("the wait", () => {
  it.each([
    ["absent", null, [250, 500]],
    ["unreadable", "soon", [250, 500]],
    ["empty", "", [250, 500]],
    ["hexadecimal", "0x10", [250, 500]],
    ["huge", "3600", [30250, 30500]],
    ["negative", "-4", [250, 500]],
    ["a date long past", "Wed, 21 Oct 2015 07:28:00 GMT", [250, 500]],
    ["a date far ahead", "Fri, 01 Jan 2100 00:00:00 GMT", [30250, 30500]],
  ])("Retry-After %s", async (_name, retryAfter, expected) => {
    const { nova } = client([
      busy({ retryAfter }),
      busy({ retryAfter }),
      busy({ retryAfter }),
    ]);

    await expect(nova.submitScore("run-01H", SCORE)).rejects.toThrow(ServerBusyError);

    expect(waits).toEqual(expected);
  });
});
