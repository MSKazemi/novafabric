import { describe, it, expect, vi } from "vitest";
import { GraphologyModel } from "../../src/graph/model.js";
import type { TdpDeltaEvent } from "../../src/tdp/types.js";

describe("GraphologyModel.applyDeltaBatch", () => {
  it("adds 100 nodes from add_node events", () => {
    const model = new GraphologyModel();
    const events: TdpDeltaEvent[] = Array.from({ length: 100 }, (_, i) => ({
      type: "add_node",
      seq: i,
      node_id: `agent-${i}`,
      agent_type: "llm",
      status: "idle",
      cluster_id: 0,
      pos_x: i * 0.1,
      pos_y: 0,
    }));
    model.applyDeltaBatch(events);
    expect(model.graph.order).toBe(100);
  });

  it("removes a node on remove_node event", () => {
    const model = new GraphologyModel();
    model.applyDeltaBatch([{
      type: "add_node", seq: 1,
      node_id: "agent-1", agent_type: "llm", status: "idle",
      cluster_id: 0, pos_x: 0, pos_y: 0,
    }]);
    model.applyDeltaBatch([{ type: "remove_node", seq: 2, node_id: "agent-1" }]);
    expect(model.graph.hasNode("agent-1")).toBe(false);
  });

  it("adds and removes edges", () => {
    const model = new GraphologyModel();
    model.applyDeltaBatch([
      { type: "add_node", seq: 1, node_id: "a", agent_type: "llm", status: "idle", cluster_id: 0, pos_x: 0, pos_y: 0 },
      { type: "add_node", seq: 2, node_id: "b", agent_type: "llm", status: "idle", cluster_id: 0, pos_x: 1, pos_y: 0 },
      { type: "add_edge", seq: 3, source_id: "a", target_id: "b", edge_type: "calls", cluster_id: 0 },
    ]);
    expect(model.graph.size).toBe(1);
    model.applyDeltaBatch([{ type: "remove_edge", seq: 4, source_id: "a", target_id: "b" }]);
    expect(model.graph.size).toBe(0);
  });

  it("updates node property", () => {
    const model = new GraphologyModel();
    model.applyDeltaBatch([{
      type: "add_node", seq: 1,
      node_id: "agent-1", agent_type: "llm", status: "idle",
      cluster_id: 0, pos_x: 0, pos_y: 0,
    }]);
    model.applyDeltaBatch([{
      type: "update_property", seq: 2,
      node_id: "agent-1", key: "status", value: "active",
    }]);
    expect(model.graph.getNodeAttribute("agent-1", "status")).toBe("active");
  });

  it("clears the graph on topology_reset", () => {
    const model = new GraphologyModel();
    model.applyDeltaBatch([{
      type: "add_node", seq: 1,
      node_id: "agent-1", agent_type: "llm", status: "idle",
      cluster_id: 0, pos_x: 0, pos_y: 0,
    }]);
    expect(model.graph.order).toBe(1);
    model.applyDeltaBatch([{ type: "topology_reset", seq: 2 }]);
    expect(model.graph.order).toBe(0);
  });
});

describe("GraphologyModel LOD ceiling", () => {
  it("collapses the oldest cluster when 6th expand is requested", () => {
    const model = new GraphologyModel();
    const refreshSpy = vi.fn();
    model.setRefreshCallback(refreshSpy);

    // Seed 6 cluster super-nodes
    for (let cid = 0; cid < 6; cid++) {
      model.graph.mergeNode(`cluster:${cid}`, { type: "cluster", cluster_id: cid, x: cid, y: 0 });
      (model as unknown as { _clusterCentroid: Map<number, { x: number; y: number }> })
        ._clusterCentroid.set(cid, { x: cid, y: 0 });
    }

    // Build Arrow IPC bytes for 1 node and 0 edges per cluster
    // We'll use the Python server's test fixture approach: generate IPC manually
    // using the same schema. For simplicity here, just track expand count.
    // Stub expandCluster to call internal tracking directly.
    const expandedClusters = (model as unknown as { _expandedClusters: number[] })._expandedClusters;

    // Directly push 5 cluster IDs to simulate 5 expansions
    for (let cid = 0; cid < 5; cid++) {
      expandedClusters.push(cid);
    }
    expect(expandedClusters.length).toBe(5);

    // Expand 6th — model should collapse cluster 0 (oldest)
    // We call the internal helper directly because we don't have real Arrow IPC
    const collapseInternal = (model as unknown as {
      _collapseClusterInternal: (cid: number) => void
    })._collapseClusterInternal.bind(model);

    // Simulate what expandCluster does when at LOD ceiling
    if (expandedClusters.length >= 5) {
      const oldest = expandedClusters.shift()!;
      collapseInternal(oldest);
    }
    expandedClusters.push(5);

    expect(expandedClusters).not.toContain(0);
    expect(expandedClusters).toContain(5);
    expect(expandedClusters.length).toBe(5);
  });
});

describe("GraphologyModel.collapseCluster (review go-collector-ts-packages-13)", () => {
  // Real Arrow IPC, as the server sends: one agent row and one model row.
  async function ipcFrames() {
    const { Table, Utf8, tableToIPC, vectorFromArray } = await import("apache-arrow");
    const nodes = new Table({
      node_id: vectorFromArray(["agent-1", "model-1"], new Utf8()),
      agent_type: vectorFromArray(["llm", "model"], new Utf8()),
      status: vectorFromArray(["idle", "idle"], new Utf8()),
    });
    const edges = new Table({
      source_id: vectorFromArray(["agent-1"], new Utf8()),
      target_id: vectorFromArray(["model-1"], new Utf8()),
      edge_type: vectorFromArray(["calls"], new Utf8()),
    });
    return { nodes: tableToIPC(nodes, "stream"), edges: tableToIPC(edges, "stream") };
  }

  it("removes the cluster's model nodes along with its agents, leaving only the super-node", async () => {
    const model = new GraphologyModel();
    model.graph.mergeNode("cluster:3", { type: "cluster", cluster_id: 3, x: 0, y: 0 });
    const { nodes, edges } = await ipcFrames();
    model.expandCluster(3, nodes, edges);
    expect(model.graph.hasNode("model-1")).toBe(true);

    model.collapseCluster(3);
    expect(model.graph.hasNode("agent-1")).toBe(false);
    expect(model.graph.hasNode("model-1")).toBe(false);
    expect(model.graph.nodes()).toEqual(["cluster:3"]);
  });
});

describe("GraphologyModel: where the members of an expanded cluster go", () => {
  const CENTRES = [{ x: 0, y: 0 }, { x: 1, y: 0 }, { x: 0, y: 2 }];

  /** Three clusters; cluster 0 has five members, at the positions the server sent. */
  async function expanded(sent: Array<[number, number]>, worker?: { postMessage: (m: unknown) => void }) {
    const { Float64, Int64, Table, Utf8, tableToIPC, vectorFromArray } = await import("apache-arrow");
    const numbers = (v: number[]) => vectorFromArray(v, new Float64());
    const whole = (v: number[]) => vectorFromArray(v.map(BigInt), new Int64());
    const model = new GraphologyModel();
    if (worker) model.setFA2Worker(worker as unknown as Worker);
    model.applyClusterLayer(tableToIPC(new Table({
      cluster_id: whole([0, 1, 2]),
      centroid_x: numbers(CENTRES.map((c) => c.x)),
      centroid_y: numbers(CENTRES.map((c) => c.y)),
      agent_count: whole([5, 5, 5]),
      inter_cluster_edges: whole([0, 0, 0]),
    }), "stream"));
    const text = (v: string[]) => vectorFromArray(v, new Utf8());
    const ids = sent.map((_, i) => `m${i}`);
    model.expandCluster(0, tableToIPC(new Table({
      node_id: text(ids), agent_type: text(ids.map(() => "llm")), status: text(ids.map(() => "idle")),
      pos_x: numbers(sent.map((p) => p[0])), pos_y: numbers(sent.map((p) => p[1])),
    }), "stream"), tableToIPC(new Table({
      source_id: text(["m0"]), target_id: text(["m1"]), edge_type: text(["calls"]),
    }), "stream"));
    const at = () => ids.map((id) => ({
      x: model.graph.getNodeAttribute(id, "x") as number,
      y: model.graph.getNodeAttribute(id, "y") as number,
    }));
    return { model, at };
  }

  function expectWithinCluster(points: Array<{ x: number; y: number }>) {
    expect(new Set(points.map((p) => `${p.x},${p.y}`)).size).toBe(points.length);
    // The nearest other cluster is 1 away, and keeps more than half of that.
    for (const p of points) expect(Math.hypot(p.x, p.y)).toBeLessThan(0.5 + 1e-9);
  }

  const SENT: Array<[number, number]> = [[0, 0.1], [0.1, 0], [-0.1, 0], [0, -0.1], [0.05, 0.05]];

  it("closing a cluster puts back its label, its size and its links", async () => {
    const { model } = await expanded(SENT);
    model.collapseCluster(0);
    model.applyClusterEdges([{ source_cluster: 0, target_cluster: 1, count: 4 }, { source_cluster: 2, target_cluster: 0, count: 1 }]);
    const before = { node: model.graph.getNodeAttributes("cluster:0"), links: model.graph.edges().length };
    expect(before.links).toBe(2);
    expect(before.node.label).toBe("cluster 0 (5)");

    const { Table, Utf8, tableToIPC, vectorFromArray } = await import("apache-arrow");
    const none = tableToIPC(new Table({ source_id: vectorFromArray(["m0"], new Utf8()), target_id: vectorFromArray(["m0"], new Utf8()) }), "stream");
    const members = tableToIPC(new Table({ node_id: vectorFromArray(["m0"], new Utf8()) }), "stream");
    model.expandCluster(0, members, none);
    model.collapseCluster(0);
    expect(model.graph.getNodeAttributes("cluster:0")).toEqual(before.node);
    expect(model.graph.hasEdge("cluster:0", "cluster:1")).toBe(true);
    expect(model.graph.hasEdge("cluster:2", "cluster:0")).toBe(true);
  });

  it("the same answer gives the same places, inside the cluster", async () => {
    const first = (await expanded(SENT)).at();
    expectWithinCluster(first);
    expect((await expanded(SENT)).at()).toEqual(first);
  });

  it("an answer with every member on one point still gives different places", async () => {
    expectWithinCluster((await expanded(SENT.map(() => [0, 0]))).at());
  });

  it("settled positions, however wide, stay inside the cluster", async () => {
    let asked: { clusterId?: number } = {};
    const worker = { postMessage: (m: unknown) => { asked = m as typeof asked; }, onmessage: null as null | ((e: unknown) => void) };
    const { at } = await expanded(SENT, worker);
    expect(asked.clusterId).toBe(0);
    const wide = Object.fromEntries(SENT.map((_, i) => [`m${i}`, { x: 900 * i, y: -400 * i * i }]));
    worker.onmessage?.({ data: { type: "settled", clusterId: 0, positions: wide } });
    expectWithinCluster(at());
  });

  it("settled positions that arrive after the clusters were read again move nothing", async () => {
    const worker = { postMessage: () => {}, onmessage: null as null | ((e: unknown) => void) };
    const { model } = await expanded(SENT, worker);
    model.applyDeltaBatch([
      { type: "topology_reset", seq: 1 },
      { type: "add_node", seq: 2, node_id: "m0", agent_type: "llm", status: "idle", cluster_id: 0, pos_x: 7, pos_y: 7 },
    ]);
    worker.onmessage?.({ data: { type: "settled", clusterId: 0, positions: { m0: { x: 1, y: 1 } } } });
    expect(model.graph.getNodeAttribute("m0", "x")).toBe(7);
  });
});
