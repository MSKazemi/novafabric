/**
 * TV-5 snapshot loading: a non-OK answer was dropped without a word (the canvas kept the
 * previous window, or said "No snapshot data yet" for a failed read). It is an error now.
 */
import { describe, expect, it, vi } from "vitest";

import {
  createLoadSequencer,
  fetchTv5Snapshot,
  snapshotFailureText,
} from "../../src/components/topology/snapshotLoad.js";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

describe("fetchTv5Snapshot", () => {
  it("returns the snapshot object on a good answer, asking for the encoded window", async () => {
    const fetchImpl = vi.fn(async () => json({ positions: { a: [0, 0, 0] }, edges: [] }));
    const snap = await fetchTv5Snapshot(fetchImpl, "w 1");
    expect(snap).toEqual({ positions: { a: [0, 0, 0] }, edges: [] });
    expect(fetchImpl).toHaveBeenCalledWith("/api/tv5/snapshot/w%201", expect.anything());
  });

  it("throws on a non-OK answer instead of returning nothing", async () => {
    await expect(fetchTv5Snapshot(async () => json({ detail: "x" }, 500), "w1")).rejects.toThrow("HTTP 500");
    await expect(fetchTv5Snapshot(async () => json({}, 404), "w1")).rejects.toThrow("HTTP 404");
  });

  it("throws on a body that is not an object", async () => {
    await expect(fetchTv5Snapshot(async () => json([1, 2]), "w1")).rejects.toThrow("not an object");
    await expect(fetchTv5Snapshot(async () => json(null), "w1")).rejects.toThrow("not an object");
  });

  it("passes a network failure through", async () => {
    await expect(
      fetchTv5Snapshot(async () => { throw new TypeError("Failed to fetch"); }, "w1"),
    ).rejects.toThrow("Failed to fetch");
  });
});

describe("snapshotFailureText", () => {
  it("names the window, the reason and what is still on screen", () => {
    expect(snapshotFailureText("w2", new Error("HTTP 500"), "w1")).toBe(
      "Failed to load snapshot w2: HTTP 500 — still showing window w1",
    );
    expect(snapshotFailureText("w1", "boom", null)).toBe("Failed to load snapshot w1: boom — nothing is shown");
  });
});

describe("createLoadSequencer", () => {
  it("lets only the newest load apply", () => {
    const seq = createLoadSequencer();
    const first = seq.start();
    expect(seq.isLatest(first)).toBe(true);
    const second = seq.start();
    expect(seq.isLatest(first)).toBe(false);
    expect(seq.isLatest(second)).toBe(true);
  });
});
