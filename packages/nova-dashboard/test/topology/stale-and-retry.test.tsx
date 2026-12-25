// @vitest-environment jsdom
/**
 * A failed or partial load of the live topology is marked and can be tried again, and an
 * old graph or list is never shown as the current one.
 *
 * - The graph: a failed first read replaced the whole page with an error and no way back;
 *   a failed links read hid clusters that had loaded; a `topology_reset` cleared the graph
 *   and nothing filled it again; a reconnected stream dropped the "disconnected" notice
 *   over a graph that could have missed any number of changes.
 * - The Table and Treemap views, and the 3D view: a failed read had no retry.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const seen = vi.hoisted(() => ({
  model: [] as string[],
  replaced: 0,
  delta: null as null | ((ev: { type: string; seq: number }) => void),
  status: null as null | ((stream: string, up: boolean) => void),
}));

vi.mock("../../src/renderer/renderer.js", () => ({
  SigmaRenderer: class {
    setNodeClickHandler(): void {}
    fit(): void {}
    applyLayeredLayout(): void {
      seen.model.push("layered");
    }
    graphReplaced(): void {
      seen.replaced += 1;
    }
    restoreForceLayout(): void {}
    destroy(): void {}
  },
}));
vi.mock("../../src/tdp/client.js", () => ({
  TDPClient: class {
    connect(): void {}
    disconnect(): void {}
    onTopologyDelta(h: typeof seen.delta): void {
      seen.delta = h;
    }
    onMetricFrame(): void {}
    onStreamStatus(h: typeof seen.status): void {
      seen.status = h;
    }
    onSubgraphExpand(): void {}
    sendExpandRequest(): void {}
  },
}));
vi.mock("../../src/graph/model.js", () => ({
  GraphologyModel: class {
    setFA2Worker(): void {}
    applyClusterLayer(): void {
      seen.model.push("clusters");
    }
    applyClusterEdges(): void {
      seen.model.push("links");
    }
    applyDeltaBatch(events: Array<{ type: string }>): void {
      seen.model.push(...events.map((e) => e.type));
    }
    expandCluster(): void {}
  },
}));
vi.mock("../../src/auth/serveToken.js", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../src/auth/serveToken.js")>()),
  getServeToken: () => "tok",
}));
vi.mock("@react-three/fiber", () => ({ Canvas: () => null }));
vi.mock("@react-three/drei", () => ({ OrbitControls: () => null, Text: () => null }));

import App from "../../src/App.js";
import { TableView } from "../../src/components/topology/TableView.js";
import { TreemapView } from "../../src/components/topology/TreemapView.js";
import { LAYOUT_FAILED, TV5Panel } from "../../src/components/topology/TV5Panel.js";
import { useTV5Store } from "../../src/components/topology/tv5Store.js";

class FakeSocket {
  static last: FakeSocket;
  static count = 0;
  onopen: (() => void) | null = null;
  onmessage: unknown = null;
  onclose: (() => void) | null = null;
  constructor() {
    FakeSocket.last = this;
    FakeSocket.count += 1;
  }
  send(): void {}
  close(): void {
    this.onclose?.();
  }
}

/** HTTP status by the last part of the path; 200 when absent. */
let status: Record<string, number>;
let clusters: number;
/** What the server says it could not do (a response header); null when all is well. */
let problem: string | null;
/** When set, the cluster layer waits for it. */
let gate: Promise<void> | null;
let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  status = {};
  clusters = 1;
  problem = null;
  gate = null;
  seen.model.length = 0;
  FakeSocket.count = 0;
  useTV5Store.setState({ selectedWindowId: null, selectedNodeId: null });
  vi.stubGlobal("WebSocket", FakeSocket);
  vi.stubGlobal("Worker", class { terminate(): void {} });
  vi.stubGlobal("ResizeObserver", class { observe(): void {} disconnect(): void {} });
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const name = url.split("/").pop() ?? "";
    if (name === "clusters" && gate) await gate;
    if ((status[name] ?? 200) !== 200) return new Response("x", { status: status[name] });
    const headers: Record<string, string> = problem ? { "X-Nova-Topology-Problem": problem } : {};
    if (name === "clusters") return new Response(new ArrayBuffer(0), { headers });
    if (name === "cluster-edges") return Response.json([]);
    if (name === "stream-ticket") return Response.json({ ticket: "one-time" });
    if (name === "windows") return Response.json([{ windowId: "w1", timestamp: 1, tier: "fine" }], { headers });
    if (name === "w1") return Response.json({ positions: { a: [0, 0, 0] }, edges: [] });
    if (name === "cluster-list") {
      return Response.json(
        Array.from({ length: clusters }, (_, i) => ({ cluster_id: i, agent_count: 1, inter_cluster_edges: 0 })),
      );
    }
    return Response.json({});
  }));
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation((() => ({})) as never);
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function settle(): Promise<void> {
  for (let i = 0; i < 20; i++) await act(async () => { await Promise.resolve(); });
}

async function show(element: React.ReactElement): Promise<void> {
  await act(async () => { root.render(element); });
  await settle();
}

async function click(label: string): Promise<void> {
  const b = [...container.querySelectorAll("button")].find((x) => x.textContent === label);
  if (!b) throw new Error(`no button ${label} in: ${container.textContent}`);
  await act(async () => { b.click(); });
  await settle();
}

const alert = (): string => container.querySelector('[role="alert"]')?.textContent ?? "";

describe("the cluster graph", () => {
  it("a layout the server could not compute is said over the graph, not over the lists", async () => {
    problem = "layout";
    await show(<App />);
    expect(alert()).toMatch(/could not compute the layout.*means nothing/);
    await click("Table");
    expect(alert()).toBe("");
  });

  it("an old grouping is said in every view, until a grouping works", async () => {
    problem = "grouping";
    await show(<App />);
    expect(alert()).toMatch(/could not group the graph anew/);
    await click("Table");
    expect(alert()).toMatch(/could not group the graph anew/);
    problem = null;
    await act(async () => { seen.delta?.({ type: "topology_reset", seq: 9 }); });
    await settle();
    expect(alert()).toBe("");
  });

  it("a failed first read keeps the page and can be retried", async () => {
    status.clusters = 500;
    await show(<App />);
    expect(alert()).toMatch(/could not be loaded .*HTTP 500/);
    status = {};
    await click("Retry");
    expect(alert()).toBe("");
    expect(seen.model).toEqual(["clusters", "links"]);
  });

  it("clusters without their links are shown and marked as partial", async () => {
    status["cluster-edges"] = 503;
    await show(<App />);
    expect(seen.model).toEqual(["clusters"]);
    expect(alert()).toMatch(/links between clusters could not be loaded .*HTTP 503/);
    status = {};
    await click("Retry");
    expect(alert()).toBe("");
    expect(seen.model.at(-1)).toBe("links");
  });

  it("a server without the links route still shows its clusters", async () => {
    status["cluster-edges"] = 404;
    await show(<App />);
    expect(seen.model).toEqual(["clusters"]);
    expect(container.textContent).not.toContain("not enabled");
    expect(alert()).toMatch(/links between clusters could not be loaded .*HTTP 404/);
  });

  it("a server-side regrouping reads the clusters again instead of leaving an empty graph", async () => {
    await show(<App />);
    seen.model.length = 0;
    await act(async () => { seen.delta?.({ type: "topology_reset", seq: 9 }); });
    await settle();
    expect(seen.model).toEqual(["topology_reset", "clusters", "links"]);
  });

  it("when that read fails, the old graph stays and is marked as old", async () => {
    await show(<App />);
    seen.model.length = 0;
    status.clusters = 502;
    await act(async () => { seen.delta?.({ type: "topology_reset", seq: 9 }); });
    await settle();
    expect(seen.model).toEqual([]); // not cleared
    expect(alert()).toMatch(/Reload failed .*HTTP 502.*from the last successful load/);
    status = {};
    await click("Retry");
    expect(alert()).toBe("");
    expect(seen.model).toEqual(["topology_reset", "clusters", "links"]);
  });

  it("changes that arrive during a reload are applied on top of it", async () => {
    await show(<App />);
    seen.model.length = 0;
    let open = (): void => {};
    gate = new Promise((resolve) => { open = resolve; });
    await act(async () => {
      seen.delta?.({ type: "topology_reset", seq: 9 });
      seen.delta?.({ type: "add_node", seq: 10 });
    });
    expect(seen.model).toEqual([]);
    open();
    await settle();
    expect(seen.model).toEqual(["topology_reset", "clusters", "add_node", "links"]);
  });

  it("a reconnected stream reads the clusters again; the first connection does not", async () => {
    await show(<App />);
    seen.model.length = 0;
    await act(async () => { seen.status?.("topology", true); });
    await settle();
    expect(seen.model).toEqual([]);
    await act(async () => { seen.status?.("topology", false); });
    expect(alert()).toMatch(/Live updates are disconnected/);
    await act(async () => { seen.status?.("topology", true); });
    await settle();
    expect(seen.model).toEqual(["topology_reset", "clusters", "links"]);
  });

  it("a regrouping refreshes an open table and keeps the call-graph layout", async () => {
    await show(<App />);
    await click("Table");
    expect(container.textContent).toContain("1 clusters");
    clusters = 3;
    seen.replaced = 0;
    await act(async () => { seen.delta?.({ type: "topology_reset", seq: 9 }); });
    await settle();
    expect(container.textContent).toContain("3 clusters");
    expect(seen.replaced, "the hidden graph is told that its saved places are old").toBe(1);

    await click("Call-graph");
    seen.model.length = 0;
    await act(async () => { seen.delta?.({ type: "topology_reset", seq: 10 }); });
    await settle();
    expect(seen.model.at(-1)).toBe("layered");
  });
});

describe.each([
  ["Table", TableView],
  ["Treemap", TreemapView],
])("the %s view", (_name, View) => {
  it("a failed first read can be retried", async () => {
    status["cluster-list"] = 500;
    await show(<View token="t" onSelectCluster={() => {}} />);
    expect(alert()).toMatch(/could not be loaded .*HTTP 500/);
    status = {};
    await click("Retry");
    expect(alert()).toBe("");
  });

  it("a failed reload keeps the last clusters and says so", async () => {
    clusters = 2;
    const view = (version: number) => <View token="t" onSelectCluster={() => {}} version={version} />;
    await show(view(0));
    status["cluster-list"] = 502;
    await show(view(1));
    expect(alert()).toMatch(/Reload failed .*HTTP 502.*from the last successful load/);
    expect(container.querySelectorAll("tbody tr, svg g")).toHaveLength(2);
  });
});

describe("the 3D view", () => {
  it("a layout that failed is said when the view opens, and cleared by a new snapshot", async () => {
    problem = "layout";
    await show(<TV5Panel token="t" />);
    expect(alert()).toBe(LAYOUT_FAILED);
    const message = FakeSocket.last.onmessage as (e: { data: string }) => void;
    await act(async () => { message({ data: JSON.stringify({ type: "snapshot", windowId: "w1" }) }); });
    await settle();
    expect(alert()).toBe("");
    await act(async () => { message({ data: JSON.stringify({ type: "layout_failed" }) }); });
    expect(alert()).toBe(LAYOUT_FAILED);
  });

  it("a failed window list can be retried", async () => {
    status.windows = 500;
    await show(<TV5Panel token="t" />);
    expect(alert()).toContain("HTTP 500");
    status = {};
    await click("Retry");
    expect(alert()).toBe("");
    expect(container.textContent).toContain("Showing window w1");
  });

  it("a failed snapshot can be retried", async () => {
    status.w1 = 503;
    await show(<TV5Panel token="t" />);
    expect(alert()).toContain("Failed to load snapshot w1: HTTP 503");
    status = {};
    await click("Retry");
    expect(alert()).toBe("");
    expect(container.textContent).toContain("Showing window w1");
  });

  it("a closed live connection is said in words and can be opened again", async () => {
    await show(<TV5Panel token="t" />);
    await act(async () => { FakeSocket.last.onopen?.(); });
    expect(container.textContent).not.toContain("Live updates are disconnected");
    await act(async () => { FakeSocket.last.onclose?.(); });
    expect(container.textContent).toContain("Live updates are disconnected");
    const before = FakeSocket.count;
    await click("Retry");
    expect(FakeSocket.count).toBe(before + 1);
    await act(async () => { FakeSocket.last.onopen?.(); });
    expect(container.textContent).not.toContain("Live updates are disconnected");
  });
});
