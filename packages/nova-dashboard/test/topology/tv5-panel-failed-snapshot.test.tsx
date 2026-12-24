// @vitest-environment jsdom
/**
 * TV5Panel: a snapshot that failed to load was dropped without a word. On the first load
 * the panel said "No snapshot data yet"; later, the canvas kept the previous window's
 * graph as if it were the new one. The panel now says the load failed and which window
 * is still shown, and a later good snapshot clears the message.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// The 3D canvas needs WebGL, which jsdom does not have.
vi.mock("@react-three/fiber", () => ({ Canvas: () => null }));
vi.mock("@react-three/drei", () => ({ OrbitControls: () => null, Text: () => null }));

import { TV5Panel } from "../../src/components/topology/TV5Panel.js";
import { useTV5Store } from "../../src/components/topology/tv5Store.js";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

const GOOD = { positions: { a: [0, 0, 0] }, edges: [] };

class FakeWebSocket {
  static last: FakeWebSocket | null = null;
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  constructor() {
    FakeWebSocket.last = this;
  }
  send(): void {}
  close(): void {}
}

let snapshots: Record<string, Response | (() => Response)>;
let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  useTV5Store.setState({ selectedWindowId: null, selectedNodeId: null });
  snapshots = {};
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url === "/api/stream-ticket") return json({ ticket: "one-time" });
      if (url.endsWith("/api/tv5/windows")) return json([{ windowId: "w1", timestamp: 1, tier: "fine" }]);
      const id = decodeURIComponent(url.split("/api/tv5/snapshot/")[1] ?? "");
      const r = snapshots[id];
      if (!r) return json({}, 404);
      return typeof r === "function" ? r() : r;
    }),
  );
  vi.stubGlobal("WebSocket", FakeWebSocket);
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

function alertText(): string | null {
  return container.querySelector('[role="alert"] span')?.textContent ?? null;
}

async function push(windowId: string): Promise<void> {
  await act(async () => {
    FakeWebSocket.last?.onmessage?.({ data: JSON.stringify({ type: "snapshot", windowId }) });
  });
}

describe("TV5Panel failed snapshot", () => {
  it("a failed first snapshot says so, never 'No snapshot data yet'", async () => {
    snapshots.w1 = json({ detail: "boom" }, 500);
    await act(async () => { root.render(<TV5Panel token="t" />); });
    await vi.waitFor(() => expect(alertText()).toBe("Failed to load snapshot w1: HTTP 500 — nothing is shown"));
    expect(container.textContent).not.toContain("No snapshot data yet");
  });

  it("a failed later snapshot names the window still shown, and a good one clears it", async () => {
    snapshots.w1 = json(GOOD);
    await act(async () => { root.render(<TV5Panel token="t" />); });
    await vi.waitFor(() => expect(container.textContent).toContain("Showing window w1"));
    expect(alertText()).toBeNull();

    snapshots.w2 = json({}, 503);
    await push("w2");
    await vi.waitFor(() =>
      expect(alertText()).toBe("Failed to load snapshot w2: HTTP 503 — still showing window w1"),
    );
    expect(container.textContent).toContain("Showing window w1");

    snapshots.w3 = json(GOOD);
    await push("w3");
    await vi.waitFor(() => expect(container.textContent).toContain("Showing window w3"));
    expect(alertText()).toBeNull();
  });

  it("an empty window list with good reads still says 'No snapshot data yet'", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json([])));
    await act(async () => { root.render(<TV5Panel token="t" />); });
    await vi.waitFor(() => expect(container.textContent).toContain("No snapshot data yet"));
    expect(alertText()).toBeNull();
  });
});
