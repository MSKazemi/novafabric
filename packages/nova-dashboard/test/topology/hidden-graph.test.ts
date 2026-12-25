/**
 * The graph while another view is open: its container is `display: none`, so it is 0 px wide.
 *
 * Sigma measures its container on every render and throws when it has no width, and every
 * change of the graph, a camera move and a window resize ends in a render. Our own refresh
 * renders at once, so the error also ended the model update that asked for it, half done.
 *
 * `sigma` needs WebGL2 and is a fake here that keeps the parts this is about: refresh()
 * renders at once unless it is told to schedule, and every render measures and throws, as in
 * sigma 4.1. The real one is in the live browser test.
 */
import Graph from "graphology";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { created, FakeSigma } = vi.hoisted(() => {
  const created: any[] = [];
  class FakeSigma {
    draws: Array<{ width: number; height: number; nodes: string[] }> = [];
    fits: unknown[] = [];
    width = 0;
    height = 0;
    renderFrame = false;
    constructor(public graph: Graph, public container: { offsetWidth: number; offsetHeight: number }) {
      created.push(this);
      graph.on("nodeAdded", () => this.scheduleRender());
      graph.on("nodeAttributesUpdated", () => this.scheduleRender());
      this.refresh();
    }
    on() { return this; }
    getContainer() { return this.container; }
    getDimensions() { return { width: this.width, height: this.height }; }
    getCamera() {
      return {
        reset: () => Promise.resolve(),
        animate: (state: unknown) => { this.fits.push(state); return Promise.resolve(); },
      };
    }
    refresh(opts?: { schedule?: boolean }) {
      if (opts?.schedule) this.scheduleRender();
      else this.render();
      return this;
    }
    scheduleRender() { this.renderFrame = true; return this; }
    /** The browser's next animation frame. */
    frame() { if (this.renderFrame) this.render(); }
    render() {
      this.renderFrame = false;
      this.resize();
      this.draws.push({ width: this.width, height: this.height, nodes: this.graph.nodes() });
      return this;
    }
    resize() {
      this.width = this.container.offsetWidth;
      this.height = this.container.offsetHeight;
      if (this.width === 0) throw new Error("Sigma: Container has no width.");
      return this;
    }
    kill() {}
  }
  return { created, FakeSigma };
});
vi.mock("sigma", () => ({ default: FakeSigma, DEFAULT_STYLES: { nodes: {}, edges: {} } }));

import { computeFitRatio } from "../../src/renderer/fit.js";
import { SigmaRenderer } from "../../src/renderer/renderer.js";

let observers: Array<{ callback: () => void; active: boolean }>;

beforeEach(() => {
  created.length = 0;
  observers = [];
  vi.stubGlobal("ResizeObserver", class {
    entry: { callback: () => void; active: boolean };
    constructor(callback: () => void) {
      this.entry = { callback, active: false };
      observers.push(this.entry);
    }
    observe() { this.entry.active = true; }
    disconnect() { this.entry.active = false; }
  });
});
afterEach(() => { vi.unstubAllGlobals(); });

function build() {
  const graph = new Graph({ type: "directed", multi: false });
  graph.addNode("c1", { x: 1, y: 2, size: 40 });
  graph.addNode("c2", { x: 3, y: 4, size: 20 });
  graph.addEdge("c1", "c2");
  let refresh!: (ids?: string[]) => void;
  const container = { offsetWidth: 800, offsetHeight: 600 };
  const model = { graph, setRefreshCallback: (cb: typeof refresh) => { refresh = cb; } };
  const renderer = new SigmaRenderer(container as unknown as HTMLElement, model as never);
  /** What the browser does on a change of `display` or size: the next layout reports it. */
  const resizeTo = (width: number, height: number) => {
    Object.assign(container, { offsetWidth: width, offsetHeight: height });
    for (const o of observers) if (o.active) o.callback();
  };
  return { renderer, graph, sigma: created[0]!, refresh: () => refresh(), resizeTo };
}

const place = (graph: Graph, id: string) => ({
  x: graph.getNodeAttribute(id, "x") as number,
  y: graph.getNodeAttribute(id, "y") as number,
});

describe("a hidden graph", () => {
  it("is not drawn, and a change or a window resize does not throw", () => {
    const { renderer, graph, sigma, refresh, resizeTo } = build();
    resizeTo(0, 0);
    const before = sigma.draws.length;
    graph.addNode("late", { x: 5, y: 6, size: 8 });
    expect(refresh).not.toThrow();
    expect(() => renderer.fit()).not.toThrow();
    sigma.scheduleRender(); // what sigma does on a window resize
    expect(() => sigma.frame()).not.toThrow();
    expect(sigma.draws).toHaveLength(before);
    expect(sigma.getDimensions(), "the size it had").toEqual({ width: 800, height: 600 });
  });

  it("survives the frame that was scheduled just before it was hidden", () => {
    const { graph, sigma, resizeTo } = build();
    graph.addNode("late", { x: 5, y: 6, size: 8 });
    resizeTo(0, 0);
    expect(() => sigma.frame()).not.toThrow();
    expect(sigma.getDimensions()).toEqual({ width: 800, height: 600 });
  });

  it("is drawn when it is shown again: what arrived meanwhile, at the size it has now", () => {
    const { graph, sigma, resizeTo } = build();
    resizeTo(0, 0);
    graph.addNode("late", { x: 5, y: 6, size: 8 });
    sigma.frame();
    resizeTo(500, 400);
    expect(sigma.draws.at(-1)).toEqual({ width: 500, height: 400, nodes: ["c1", "c2", "late"] });
    // Later changes are drawn as before.
    graph.addNode("later", { x: 7, y: 8, size: 8 });
    sigma.frame();
    expect(sigma.draws.at(-1)?.nodes).toContain("later");
  });

  it("is framed when it is shown, for the size it has then, and only if that was asked for", () => {
    const { renderer, sigma, resizeTo } = build();
    resizeTo(0, 0);
    resizeTo(800, 600);
    expect(sigma.fits).toEqual([]);

    resizeTo(0, 0);
    renderer.fit();
    expect(sigma.fits).toEqual([]);
    resizeTo(300, 200);
    resizeTo(310, 200);
    expect(sigma.fits).toEqual([expect.objectContaining({ ratio: computeFitRatio(40, 300, 200) })]);
  });

  it("is not watched any more once it is destroyed", () => {
    const { renderer } = build();
    expect(observers.some((o) => o.active)).toBe(true);
    renderer.destroy();
    expect(observers.some((o) => o.active)).toBe(false);
  });
});

describe("the force layout after the call graph", () => {
  it("keeps the server's place of a node that arrived while the graph was hidden", () => {
    const { renderer, graph, resizeTo } = build();
    renderer.applyLayeredLayout();
    resizeTo(0, 0);
    graph.addNode("late", { x: 5, y: 6, size: 8 });
    resizeTo(800, 600);
    renderer.applyLayeredLayout();
    expect(place(graph, "late")).not.toEqual({ x: 5, y: 6 });
    renderer.restoreForceLayout();
    expect(place(graph, "late")).toEqual({ x: 5, y: 6 });
    expect(place(graph, "c1")).toEqual({ x: 1, y: 2 });
  });

  it("does not put the places of a replaced graph on the new one", () => {
    const { renderer, graph, resizeTo } = build();
    renderer.applyLayeredLayout();
    resizeTo(0, 0);
    graph.clear();
    graph.addNode("c1", { x: 10, y: 20, size: 40 }); // same id, another cluster
    renderer.graphReplaced();
    resizeTo(800, 600);
    renderer.restoreForceLayout();
    expect(place(graph, "c1")).toEqual({ x: 10, y: 20 });
  });
});
