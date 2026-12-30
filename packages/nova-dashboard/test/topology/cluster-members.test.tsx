// @vitest-environment jsdom
/**
 * The Table view lists the agents and links inside a cluster, the text form of what the
 * graph only draws: it works without WebGL, moves focus to the list, does not open the
 * cluster in the graph, says when there is no answer to wait for, and announces a list
 * once, not every live change.
 */
import { tableFromArrays, tableToIPC } from "apache-arrow";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../src/renderer/renderer.js", () => ({
  SigmaRenderer: class {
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

type Expand = (clusterId: number, nodes: Uint8Array, edges: Uint8Array) => void;
const stream = vi.hoisted(() => ({
  expand: null as Expand | null,
  status: null as ((stream: string, up: boolean) => void) | null,
  delta: null as ((event: { type: string; seq: number }) => void) | null,
  sent: [] as number[],
  open: true,
}));
vi.mock("../../src/tdp/client.js", () => ({
  TDPClient: class {
    connect(): void {}
    disconnect(): void {}
    onTopologyDelta(handler: typeof stream.delta): void {
      stream.delta = handler;
    }
    onMetricFrame(): void {}
    onStreamStatus(handler: typeof stream.status): void {
      stream.status = handler;
    }
    onSubgraphExpand(handler: Expand): void {
      stream.expand = handler;
    }
    sendExpandRequest(clusterId: number): boolean {
      if (stream.open) stream.sent.push(clusterId);
      return stream.open;
    }
  },
}));

const expandCluster = vi.hoisted(() => vi.fn());
vi.mock("../../src/graph/model.js", () => ({
  GraphologyModel: class {
    setFA2Worker(): void {}
    applyClusterLayer(): void {}
    applyClusterEdges(): void {}
    applyDeltaBatch(): void {}
    expandCluster = expandCluster;
  },
}));

vi.mock("../../src/auth/serveToken.js", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../src/auth/serveToken.js")>()),
  getServeToken: () => "tok",
}));

vi.mock("@react-three/fiber", () => ({ Canvas: () => null }));
vi.mock("@react-three/drei", () => ({ OrbitControls: () => null, Text: () => null }));

import App from "../../src/App.js";
import { MAX_LISTED_MEMBERS } from "../../src/components/topology/ClusterMembers.js";

const ROWS = [{ cluster_id: 7, agent_count: 2, inter_cluster_edges: 1 }];
const LINKS = [
  { source_cluster: 7, target_cluster: 9, count: 4 },
  { source_cluster: 3, target_cluster: 7, count: 2 },
  { source_cluster: 3, target_cluster: 9, count: 8 },
];

function frames(agents: number): [Uint8Array, Uint8Array] {
  const ids = Array.from({ length: agents }, (_, i) => `agent-${i}`);
  const nodes = tableFromArrays({
    node_id: ids,
    agent_type: ids.map(() => "planner"),
    status: ids.map((_, i) => (i === 0 ? "error" : "idle")),
  });
  const edges = tableFromArrays({ source_id: ["agent-0"], target_id: ["agent-1"], edge_type: ["calls"] });
  return [tableToIPC(nodes), tableToIPC(edges)];
}

let linksStatus = 200;
let webgl = true;
let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  Object.assign(stream, { expand: null, status: null, delta: null, sent: [], open: true });
  expandCluster.mockReset();
  linksStatus = 200;
  webgl = true;
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    if (url.endsWith("/topology/clusters")) return new Response(new ArrayBuffer(0));
    if (url.endsWith("/topology/cluster-edges")) {
      return linksStatus === 200 ? Response.json(LINKS) : new Response("x", { status: linksStatus });
    }
    return Response.json(ROWS);
  }));
  vi.stubGlobal("Worker", class { terminate(): void {} });
  vi.stubGlobal("ResizeObserver", class { observe(): void {} disconnect(): void {} });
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

function button(label: string): HTMLButtonElement {
  const b = [...container.querySelectorAll("button")].find((x) => x.textContent === label);
  if (!b) throw new Error(`no button ${label}`);
  return b as HTMLButtonElement;
}

const LIST = "list agents and links";
const panel = () => container.querySelector<HTMLElement>('[aria-label="Agents and links of cluster 7"]');
const said = () => panel()?.querySelector('[role="status"]')?.textContent ?? "";

async function openTable(): Promise<void> {
  await act(async () => { root.render(<App />); });
  if (webgl) await act(async () => { button("Table").click(); });
  await vi.waitFor(() => expect(container.querySelector("tbody tr")).not.toBeNull());
}

async function list(): Promise<void> {
  await act(async () => { button(LIST).click(); });
}

async function answer(agents = 2): Promise<void> {
  await act(async () => { stream.expand!(7, ...frames(agents)); });
}

function cells(caption: string): string[][] {
  const table = [...panel()!.querySelectorAll("table")].find(
    (t) => t.querySelector("caption")?.textContent === caption,
  )!;
  return [...table.querySelectorAll("tbody tr")].map((tr) =>
    [...tr.querySelectorAll("td")].map((td) => td.textContent ?? ""),
  );
}

describe("the agents and links of a cluster as tables", () => {
  it("lists both, with the links to other clusters, and leaves the graph as it was", async () => {
    await openTable();
    const open = button(LIST);
    expect(open.getAttribute("aria-label")).toBe("list agents and links of cluster 7");
    await list();
    expect(stream.sent).toEqual([7]);
    expect(button("Table").getAttribute("aria-pressed")).toBe("true");
    expect(said()).toBe("Reading cluster 7…");
    expect(document.activeElement).toBe(panel()!.querySelector("h2"));
    await answer();
    expect(said()).toBe("Cluster 7: 2 agents and 1 link between them.");
    expect(cells("Agents")).toEqual([["agent-0", "planner", "error"], ["agent-1", "planner", "idle"]]);
    expect(cells("Links inside the cluster")).toEqual([["agent-0", "agent-1", "calls"]]);
    await vi.waitFor(() => expect(panel()!.textContent).toContain("to cluster 9: 4"));
    expect(panel()!.textContent).toContain("from cluster 3: 2");
    expect(panel()!.textContent).not.toContain("to cluster 9: 8");
    expect(expandCluster).not.toHaveBeenCalled();
  });

  it("works without WebGL, and closing returns focus to the button", async () => {
    webgl = false;
    await openTable();
    await list();
    await answer();
    expect(cells("Agents")).toHaveLength(2);
    await act(async () => { button("Close the list").click(); });
    expect(panel()).toBeNull();
    expect(document.activeElement).toBe(button(LIST));
  });

  it("a cluster opened in the graph still opens there", async () => {
    await openTable();
    await act(async () => { button("cluster 7").click(); });
    await answer();
    expect(expandCluster).toHaveBeenCalledTimes(1);
  });

  it("has no live region for the rows, so a live change is not announced", async () => {
    await openTable();
    await list();
    await answer();
    expect(panel()!.querySelectorAll('[role="status"], [role="alert"], [aria-live]')).toHaveLength(1);
    const before = panel()!.textContent;
    await act(async () => { stream.delta!({ type: "update_property", seq: 1 }); });
    expect(panel()!.textContent).toBe(before);
  });

  it("says when the request could not be sent", async () => {
    stream.open = false;
    await openTable();
    await list();
    expect(said()).toContain("not sent");
    expect(panel()!.querySelector("table")).toBeNull();
  });

  it("does not wait for ever when the connection drops", async () => {
    await openTable();
    await list();
    await act(async () => { stream.status!("topology", false); });
    expect(said()).toContain("dropped before the answer came");
    await act(async () => { button("List again").click(); });
    expect(stream.sent).toEqual([7, 7]);
  });

  it("marks a list read before the clusters were grouped again", async () => {
    await openTable();
    await list();
    await answer();
    await act(async () => { stream.delta!({ type: "topology_reset", seq: 2 }); });
    expect(said()).toContain("read again since");
    expect(cells("Agents")).toHaveLength(2);
  });

  it("caps the rows and says so", async () => {
    await openTable();
    await list();
    await answer(MAX_LISTED_MEMBERS + 3);
    expect(cells("Agents")).toHaveLength(MAX_LISTED_MEMBERS);
    expect(panel()!.textContent).toContain(`first ${MAX_LISTED_MEMBERS} of ${MAX_LISTED_MEMBERS + 3} agents`);
  });

  it("says when the links to other clusters could not be read", async () => {
    linksStatus = 413;
    await openTable();
    await list();
    await answer();
    await vi.waitFor(() => expect(panel()!.textContent).toContain("could not be read (HTTP 413)"));
  });
});
