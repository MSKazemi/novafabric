// @vitest-environment jsdom
/**
 * The topology page stays usable when the graph cannot be drawn, and says how to
 * enable topology when the server does not serve it.
 *
 * - Without WebGL (no GPU driver, WebGL turned off, a headless box) the graph
 *   renderer cannot start. The page shows a plain notice and opens on the table,
 *   which needs no WebGL; the graph and 3D views say why they are unavailable.
 * - With WebGL the graph views are unchanged.
 * - A server started without `--topology` answers HTTP 404 for the topology
 *   routes: the page says topology is not enabled and gives the command that
 *   enables it, instead of a bare "HTTP 404".
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// Sigma reads a WebGL context it never checks: with none it fails on its first GL call,
// as the real renderer did on a machine without WebGL.
const rendererCtor = vi.fn();
vi.mock("../../src/renderer/renderer.js", () => ({
  SigmaRenderer: class {
    constructor(container: HTMLElement) {
      rendererCtor(container);
      const gl = document.createElement("canvas").getContext("webgl2");
      if (!gl) throw new TypeError("Cannot read properties of null (reading 'blendFunc')");
    }
    setNodeClickHandler(): void {}
    fit(): void {}
    zoomIn(): void {}
    zoomOut(): void {}
    applyLayeredLayout(): void {}
    restoreForceLayout(): void {}
    graphReplaced(): void {}
    destroy(): void {}
  },
}));

const disconnect = vi.fn();
vi.mock("../../src/tdp/client.js", () => ({
  TDPClient: class {
    connect(): void {}
    disconnect(): void {
      disconnect();
    }
    onTopologyDelta(): void {}
    onMetricFrame(): void {}
    onStreamStatus(): void {}
    onSubgraphExpand(): void {}
    sendExpandRequest(): void {}
  },
}));

vi.mock("../../src/graph/model.js", () => ({
  GraphologyModel: class {
    setFA2Worker(): void {}
    applyClusterLayer(): void {}
    applyClusterEdges(): void {}
    applyDeltaBatch(): void {}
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

class FakeWorker {
  terminate(): void {}
  postMessage(): void {}
  addEventListener(): void {}
  removeEventListener(): void {}
  onmessage: unknown = null;
}

class FakeResizeObserver {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

const ROWS = [{ cluster_id: 7, agent_count: 3, inter_cluster_edges: 1 }];

let status = 200;
let webgl = true;
let fetchMock: ReturnType<typeof vi.fn>;
let container: HTMLDivElement;
let root: Root;

function respond(url: string): Response {
  if (status !== 200) return new Response("Not Found", { status });
  if (url.endsWith("/topology/clusters")) return new Response(new ArrayBuffer(0), { status: 200 });
  if (url.endsWith("/topology/cluster-edges")) return Response.json([]);
  return Response.json(ROWS);
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  status = 200;
  webgl = true;
  rendererCtor.mockReset();
  disconnect.mockReset();
  fetchMock = vi.fn(async (url: string) => respond(url));
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("Worker", FakeWorker);
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(
    (() => (webgl ? ({} as RenderingContext) : null)) as never,
  );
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

async function renderApp(): Promise<void> {
  await act(async () => {
    root.render(<App />);
  });
  // Let the fetches settle.
  for (let i = 0; i < 5; i++) await act(async () => { await Promise.resolve(); });
}

function button(label: string): HTMLButtonElement {
  const b = [...container.querySelectorAll("button")].find((x) => x.textContent === label);
  if (!b) throw new Error(`no button ${label}`);
  return b as HTMLButtonElement;
}

describe("without WebGL", () => {
  it("shows a plain notice and opens on a working table", async () => {
    webgl = false;
    await renderApp();
    const notice = container.querySelector('[role="status"]');
    expect(notice?.textContent).toMatch(/graph views need WebGL/);
    expect(notice?.textContent).toMatch(/table and treemap views work without it/);
    // The table view rendered its rows.
    expect(container.textContent).toContain("cluster 7");
    expect(button("Table").getAttribute("aria-pressed")).toBe("true");
    expect(container.textContent).not.toMatch(/Nova Dashboard error/);
  });

  it("choosing a cluster does not leave the table for a graph that cannot be drawn", async () => {
    webgl = false;
    await renderApp();
    const row = container.querySelector<HTMLElement>("tbody tr")!;
    await act(async () => { row.click(); });
    expect(container.querySelector("tbody tr")?.textContent).toContain("cluster 7");
    expect(button("Table").getAttribute("aria-pressed")).toBe("true");
    // The cluster's name opens nothing; the list button beside it works without WebGL.
    expect(row.querySelector("td button")).not.toBeNull();
    expect(row.querySelector("td")!.querySelector("button")).toBeNull();
  });

  it("disables the graph and 3D views with the reason", async () => {
    webgl = false;
    await renderApp();
    for (const label of ["Cluster", "Call-graph", "3D (experimental)"]) {
      expect(button(label).disabled, label).toBe(true);
      expect(button(label).title, label).toMatch(/needs WebGL/);
    }
    expect(button("Treemap").disabled).toBe(false);
  });

  it("never starts the renderer when no WebGL context can be made", async () => {
    webgl = false;
    await renderApp();
    expect(rendererCtor).not.toHaveBeenCalled();
  });

  it("falls back the same way when the renderer itself fails to start", async () => {
    // A context the probe gets, but the renderer cannot use (a blocklisted driver).
    webgl = true;
    rendererCtor.mockImplementationOnce(() => {
      throw new TypeError("Cannot read properties of null (reading 'blendFunc')");
    });
    await renderApp();
    expect(container.querySelector('[role="status"]')?.textContent).toMatch(/graph views need WebGL/);
    expect(container.textContent).toContain("cluster 7");
  });
});

describe("with WebGL", () => {
  it("opens on the cluster graph as before, with no notice", async () => {
    await renderApp();
    expect(rendererCtor).toHaveBeenCalledTimes(1);
    expect(container.querySelector('[role="status"]')).toBeNull();
    expect(button("Cluster").getAttribute("aria-pressed")).toBe("true");
    for (const label of ["Cluster", "Call-graph", "Treemap", "Table", "3D (experimental)"]) {
      expect(button(label).disabled, label).toBe(false);
    }
    const graph = container.querySelector<HTMLElement>('[aria-label="Agent topology graph"]');
    expect(graph?.style.display).toBe("block");
    // A plain div cannot carry a name.
    expect(graph?.getAttribute("role")).toBe("img");
  });

  it("is one landmark, and its view buttons wrap instead of leaving the page", async () => {
    await renderApp();
    const main = container.querySelector("main")!;
    expect(main).toBe(container.firstElementChild);
    const buttons = button("Table").parentElement!;
    expect(buttons.style.flexWrap).toBe("wrap");
    expect(buttons.parentElement!.style.flexWrap).toBe("wrap");
    expect(main.style.width).toBe("100%");
    expect([...container.querySelectorAll("h1")].map((h) => h.textContent)).toEqual(["Live topology"]);
    expect(container.querySelector('button[title="Zoom in"]')?.getAttribute("aria-label")).toBe("Zoom in");
  });

  it("a cluster chosen in the table opens the graph", async () => {
    await renderApp();
    await act(async () => { button("Table").click(); });
    await vi.waitFor(() => expect(container.querySelector("tbody tr button")).not.toBeNull());
    await act(async () => { button("cluster 7").click(); });
    expect(button("Cluster").getAttribute("aria-pressed")).toBe("true");
  });
});

describe("a server without --topology", () => {
  it("says topology is not enabled and how to enable it, not a bare HTTP 404", async () => {
    status = 404;
    await renderApp();
    const text = container.textContent ?? "";
    expect(text).toMatch(/Live topology is not enabled on this server/);
    expect(text).toContain("nova serve --experimental --topology");
    expect(text).not.toMatch(/Nova Dashboard error/);
    expect(container.querySelectorAll("main h1")).toHaveLength(1);
    // The streams are stopped: nothing keeps calling routes that are not there.
    expect(disconnect).toHaveBeenCalled();
  });

  it("any other failure is still reported as an error", async () => {
    status = 500;
    await renderApp();
    expect(container.textContent).toMatch(/Nova Dashboard error:.*HTTP 500/);
  });
});
