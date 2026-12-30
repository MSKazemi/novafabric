// @vitest-environment jsdom
/**
 * States that must not mislead: an unread or failed list is not "0 clusters", a dropped
 * stream is reported, a reopened 3D view loads the pinned window, and long lists are capped.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@react-three/fiber", () => ({ Canvas: () => null }));
vi.mock("@react-three/drei", () => ({ OrbitControls: () => null, Text: () => null }));

import { TableView } from "../../src/components/topology/TableView.js";
import { TreemapView } from "../../src/components/topology/TreemapView.js";
import { TV5Panel } from "../../src/components/topology/TV5Panel.js";
import { useTV5Store } from "../../src/components/topology/tv5Store.js";
import { TDPClient } from "../../src/tdp/client.js";
import { MAX_DRAWN_CLUSTERS } from "../../src/views/clusterTable.js";

class FakeSocket {
  static OPEN = 1;
  static last: FakeSocket;
  readyState = 1;
  onopen: (() => void) | null = null;
  onmessage: unknown = null;
  onclose: (() => void) | null = null;
  onerror: unknown = null;
  constructor() {
    FakeSocket.last = this;
  }
  send(): void {}
  close(): void {}
}

class FakeEventSource {
  static last: FakeEventSource;
  onmessage: ((e: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor() {
    FakeEventSource.last = this;
  }
  close(): void {}
}

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  useTV5Store.setState({ selectedWindowId: null, selectedNodeId: null });
  vi.stubGlobal("WebSocket", FakeSocket);
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal("ResizeObserver", class { observe(): void {} disconnect(): void {} });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

const rows = (n: number) =>
  Array.from({ length: n }, (_, i) => ({ cluster_id: i, agent_count: 1, inter_cluster_edges: 0 }));

describe("cluster list views", () => {
  it("a failed read is never shown as 0 clusters", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("x", { status: 500 })));
    await act(async () => { root.render(<TableView token="t" onSelectCluster={() => {}} />); });
    await vi.waitFor(() => expect(container.textContent).toContain("HTTP 500"));
    expect(container.textContent).not.toContain("0 clusters");
  });

  it("an unanswered read is not 'No clusters yet'", async () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));
    await act(async () => { root.render(<TreemapView token="t" onSelectCluster={() => {}} />); });
    expect(container.textContent).toContain("Loading clusters");
    expect(container.textContent).not.toContain("No clusters yet");
  });

  it("caps the drawn rows and says so", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json(rows(MAX_DRAWN_CLUSTERS + 5))));
    await act(async () => { root.render(<TableView token="t" onSelectCluster={() => {}} />); });
    await vi.waitFor(() =>
      expect(container.querySelectorAll("tbody tr")).toHaveLength(MAX_DRAWN_CLUSTERS),
    );
    expect(container.textContent).toContain(`${MAX_DRAWN_CLUSTERS + 5} clusters`);
  });
});

describe("the table by keyboard", () => {
  it("sorts and opens a cluster with buttons, and says how it is sorted", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json(rows(3))));
    const chosen = vi.fn();
    await act(async () => { root.render(<TableView token="t" onSelectCluster={chosen} />); });
    await vi.waitFor(() => expect(container.querySelectorAll("tbody tr")).toHaveLength(3));
    const head = container.querySelector("th")!;
    expect(head.getAttribute("aria-sort")).toBeNull();
    await act(async () => { head.querySelector("button")!.click(); });
    expect(head.getAttribute("aria-sort")).toBe("descending");
    await act(async () => { container.querySelector<HTMLElement>("tbody tr button")!.click(); });
    expect(chosen.mock.calls).toEqual([[2]]); // once, though the row listens too
  });
});

describe("stream status", () => {
  it("a frame that is not JSON is logged without its text", () => {
    const log = vi.spyOn(console, "error").mockImplementation(() => {});
    const client = new TDPClient();
    client.connect("ws://x/topology/stream", "http://x/metrics/stream");
    (FakeSocket.last.onmessage as (e: { data: string }) => void)({ data: "agent-of-alice" });
    client.disconnect();
    expect(log).toHaveBeenCalledTimes(1);
    expect(log.mock.calls[0].map(String).join(" ")).not.toContain("alice");
    log.mockRestore();
  });

  it("reports a dropped stream and its recovery", () => {
    const client = new TDPClient();
    const seen: Array<[string, boolean]> = [];
    client.onStreamStatus((s, up) => seen.push([s, up]));
    client.connect("ws://x/topology/stream", "http://x/metrics/stream");
    FakeSocket.last.onopen?.();
    FakeSocket.last.onclose?.();
    FakeEventSource.last.onerror?.();
    FakeEventSource.last.onmessage?.({ data: "{}" });
    client.disconnect();
    expect(seen).toEqual([
      ["topology", true],
      ["topology", false],
      ["metrics", false],
      ["metrics", true],
    ]);
  });
});

describe("TV5Panel reopened with a pinned window", () => {
  const windows = [
    { windowId: "new", timestamp: 2, tier: "fine" },
    { windowId: "old", timestamp: 1, tier: "fine" },
  ];

  function stub(): void {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/stream-ticket") return Response.json({ ticket: "one-time" });
      if (url.endsWith("/api/tv5/windows")) return Response.json(windows);
      return Response.json({ positions: { a: [0, 0, 0] }, edges: [] });
    }));
  }

  it("loads the pinned window, not the newest", async () => {
    stub();
    useTV5Store.setState({ selectedWindowId: "old" });
    await act(async () => { root.render(<TV5Panel token="t" />); });
    await vi.waitFor(() => expect(container.textContent).toContain("Showing window old"));
  });

  it("shows the newest window again when live is resumed", async () => {
    stub();
    useTV5Store.setState({ selectedWindowId: "old" });
    await act(async () => { root.render(<TV5Panel token="t" />); });
    await vi.waitFor(() => expect(container.textContent).toContain("Showing window old"));
    const live = [...container.querySelectorAll("button")].find((b) => b.textContent?.trim() === "GO LIVE")!;
    await act(async () => { live.click(); });
    await vi.waitFor(() => expect(container.textContent).toContain("Showing window new"));
  });

  it("drops a pin that is no longer listed", async () => {
    stub();
    useTV5Store.setState({ selectedWindowId: "gone" });
    await act(async () => { root.render(<TV5Panel token="t" />); });
    await vi.waitFor(() => expect(container.textContent).toContain("Showing window new"));
    expect(useTV5Store.getState().selectedWindowId).toBeNull();
  });
});
