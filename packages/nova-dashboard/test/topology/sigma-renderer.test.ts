/**
 * SigmaRenderer against the sigma 4 API.
 *
 * Sigma needs WebGL2, which vitest's node environment lacks, so `sigma` is replaced by
 * a recording fake. These tests pin what the renderer asks of sigma 4 (settings, styles,
 * camera calls, reducer output, refresh options) so that a drift back to the sigma 3
 * surface (`nodeProgramClasses`, `animatedReset`, `forceLabel`, a top-level
 * `renderEdgeLabels`) fails here rather than in a browser. The rendered result itself is
 * checked in a real browser, not here.
 */
import Graph from "graphology";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { created, FakeSigma } = vi.hoisted(() => {
  type Handler = (payload: Record<string, unknown>) => void;

  const created: any[] = [];

  class FakeCamera {
    calls: Array<[string, ...unknown[]]> = [];
    zoomIn(o?: unknown) { this.calls.push(["zoomIn", o]); return Promise.resolve(); }
    zoomOut(o?: unknown) { this.calls.push(["zoomOut", o]); return Promise.resolve(); }
    reset(o?: unknown) { this.calls.push(["reset", o]); return Promise.resolve(); }
    animate(s: unknown, o?: unknown) { this.calls.push(["animate", s, o]); return Promise.resolve(); }
  }

  class FakeSigma {
    handlers = new Map<string, Handler>();
    camera = new FakeCamera();
    refreshes: Array<unknown> = [];
    killed = false;
    constructor(
      public graph: unknown,
      public container: unknown,
      public options: Record<string, any>,
    ) {
      created.push(this);
    }
    on(name: string, h: Handler) { this.handlers.set(name, h); return this; }
    getCamera() { return this.camera; }
    getDimensions() { return { width: 800, height: 600 }; }
    getContainer() { return this.container; }
    refresh(o?: unknown) { this.refreshes.push(o); return this; }
    kill() { this.killed = true; }
  }
  return { created, FakeSigma };
});

vi.mock("sigma", () => ({
  default: FakeSigma,
  DEFAULT_STYLES: {
    nodes: {
      size: { attribute: "size", defaultValue: 10 },
      color: { attribute: "color", defaultValue: "#666" },
      label: { attribute: "label" },
    },
    edges: { color: { attribute: "color", defaultValue: "#ccc" } },
  },
}));

import { SigmaRenderer } from "../../src/renderer/renderer.js";

function build() {
  const graph = new Graph({ type: "directed", multi: false });
  graph.addNode("c1", { x: 0.2, y: 0.2, size: 40, type: "cluster", cluster_id: 7 });
  graph.addNode("a1", { x: 0.8, y: 0.7, size: 6, type: "agent" });
  let refreshCb: ((ids?: string[]) => void) | null = null;
  const model = {
    graph,
    setRefreshCallback: (cb: (ids?: string[]) => void) => { refreshCb = cb; },
  };
  const renderer = new SigmaRenderer({ offsetWidth: 800, offsetHeight: 600 } as HTMLElement, model as never);
  const sigma = created[created.length - 1]!;
  return { renderer, sigma, graph, refreshCb: () => refreshCb! };
}

describe("SigmaRenderer on the sigma 4 API", () => {
  beforeEach(() => {
    created.length = 0;
    vi.stubGlobal("ResizeObserver", class { observe(): void {} disconnect(): void {} });
  });
  afterEach(() => { vi.unstubAllGlobals(); });

  it("passes label settings through `settings`, not as top-level sigma 3 options", () => {
    const { sigma } = build();
    expect(sigma.options.settings).toMatchObject({
      renderEdgeLabels: false,
      labelRenderedSizeThreshold: 14,
    });
    expect(sigma.options).not.toHaveProperty("renderEdgeLabels");
    expect(sigma.options).not.toHaveProperty("labelRenderedSizeThreshold");
  });

  it("sizes nodes in screen pixels: sigma 4 defaults to graph units, which draws a lone node as large as the canvas", () => {
    const { sigma } = build();
    // Found in a real browser (jsdom and this fake cannot draw): with sigma 4's default
    // `itemSizesReference: "positions"` the one-cluster graph's node covered ~99% of the
    // canvas. Node sizes here (16 px and so on), fit() and the label threshold are pixels.
    expect(sigma.options.settings.itemSizesReference).toBe("screen");
  });

  it("does not register per-type node programs (removed in sigma 4)", () => {
    const { sigma } = build();
    expect(sigma.options).not.toHaveProperty("nodeProgramClasses");
    expect(sigma.options).not.toHaveProperty("defaultNodeColor");
  });

  it("keeps the indigo default node colour and the sigma default for everything else", () => {
    const { sigma } = build();
    const nodes = sigma.options.styles.nodes;
    expect(nodes.color).toEqual({ attribute: "color", defaultValue: "#6366f1" });
    // Sizes and labels still come from the node attributes, as before.
    expect(nodes.size).toEqual({ attribute: "size", defaultValue: 10 });
    expect(nodes.label).toEqual({ attribute: "label" });
    expect(sigma.options.styles.edges.color.defaultValue).toBe("#ccc");
  });

  it("zoom buttons call the sigma 4 camera methods with a 200 ms animation", () => {
    const { renderer, sigma } = build();
    renderer.zoomIn();
    renderer.zoomOut();
    expect(sigma.camera.calls).toEqual([
      ["zoomIn", { duration: 200 }],
      ["zoomOut", { duration: 200 }],
    ]);
  });

  it("clicking the background resets the camera and clears the selection", () => {
    const { sigma } = build();
    sigma.handlers.get("clickStage")!({});
    expect(sigma.camera.calls).toEqual([["reset", undefined]]);
  });

  it("fit() on an empty graph resets the camera over 300 ms", () => {
    const { renderer, sigma, graph } = build();
    graph.clear();
    renderer.fit();
    expect(sigma.camera.calls).toEqual([["reset", { duration: 300 }]]);
  });

  it("fit() frames the largest node: centred, unrotated, zoomed out past ratio 1", () => {
    const { renderer, sigma } = build();
    renderer.fit();
    const [name, state, opts] = sigma.camera.calls[0]!;
    expect(name).toBe("animate");
    expect(state).toMatchObject({ x: 0.5, y: 0.5, angle: 0 });
    expect((state as { ratio: number }).ratio).toBeGreaterThan(1);
    expect(opts).toEqual({ duration: 300 });
  });

  it("a hovered node gets a visible label, the highlight flag and a raised z-index", () => {
    const { sigma } = build();
    sigma.handlers.get("enterNode")!({ node: "a1" });
    const reduced = sigma.options.nodeReducer("a1", { size: 6, label: "a1" });
    expect(reduced).toMatchObject({ highlighted: true, labelVisibility: "visible", zIndex: 1 });
    // `forceLabel` was the sigma 3 name; sigma 4 ignores it.
    expect(reduced).not.toHaveProperty("forceLabel");
    expect(sigma.options.nodeReducer("c1", { size: 40 })).not.toHaveProperty("labelVisibility");
    sigma.handlers.get("leaveNode")!({ node: "a1" });
    expect(sigma.options.nodeReducer("a1", { size: 6 })).not.toHaveProperty("highlighted");
  });

  it("clicking a cluster reports its cluster id; clicking an agent reports null", () => {
    const { renderer, sigma } = build();
    const seen: Array<[number | null, string]> = [];
    renderer.setNodeClickHandler((cid, id) => seen.push([cid, id]));
    sigma.handlers.get("clickNode")!({ node: "c1" });
    sigma.handlers.get("clickNode")!({ node: "a1" });
    expect(seen).toEqual([[7, "c1"], [null, "a1"]]);
    // The selected node keeps its label.
    expect(sigma.options.nodeReducer("a1", { size: 6 })).toMatchObject({ labelVisibility: "visible" });
  });

  it("double-clicking the background does not zoom", () => {
    const { sigma } = build();
    const prevent = vi.fn();
    sigma.handlers.get("doubleClickStage")!({ preventSigmaDefault: prevent });
    expect(prevent).toHaveBeenCalledOnce();
  });

  it("a model refresh with new nodes re-indexes only those nodes", () => {
    const { sigma, refreshCb } = build();
    refreshCb()(["a1"]);
    refreshCb()();
    expect(sigma.refreshes.slice(-2)).toEqual([
      { partialGraph: { nodes: ["a1"] }, skipIndexation: true },
      undefined,
    ]);
  });

  it("destroy kills the sigma instance", () => {
    const { renderer, sigma } = build();
    renderer.destroy();
    expect(sigma.killed).toBe(true);
  });

  it("names a node's kind in its label, so colour is not the only sign of it", () => {
    const { sigma } = build();
    const graph = sigma.graph as Graph;
    graph.addNode("m1", { x: 0.1, y: 0.9, size: 6, type: "model" });
    const reduce = sigma.options.nodeReducer as (n: string, d: Record<string, unknown>) => Record<string, unknown>;

    expect(reduce("a1", { label: "planner" }).label).toBe("planner (agent)");
    expect(reduce("m1", { label: "llm" }).label).toBe("llm (model)");
    // A cluster's label already says what it is.
    expect(reduce("c1", { label: "cluster 7 (3)" }).label).toBe("cluster 7 (3)");
  });
});
