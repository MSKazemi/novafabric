/**
 * Nova Dashboard SPA — root React component.
 *
 * Wires up TDPClient → GraphologyModel → SigmaRenderer on mount and offers a
 * view-mode switcher over five complementary lenses on the same topology:
 *
 *   cluster   — 2D force layout, cluster super-nodes, click-to-expand (default)
 *   callgraph — 2D layered (dagre) layout showing run → model → tool flow
 *   treemap   — cluster sizes at a glance (area ∝ agent count)
 *   table     — sortable / searchable exact list
 *   tv5       — experimental 3D view (Three.js); kept, not default, loaded when opened
 *
 * Without WebGL the cluster, call-graph and 3D views cannot be drawn: the page then
 * opens on the table with a plain notice, and those three views say why they are off.
 * A server started without `--topology` answers HTTP 404 for the topology routes: the
 * page then says topology is not enabled and gives the command that enables it.
 * A server whose API contract or stream protocols differ from this viewer's is named
 * in a notice ({@link readCompatibilityNotice}).
 */

import { useEffect, useRef, useState } from "react";
import { TDPClient } from "./tdp/client.js";
import { GraphologyModel } from "./graph/model.js";
import { SigmaRenderer } from "./renderer/renderer.js";
import { NO_WEBGL_NOTICE, NO_WEBGL_TITLE, webglAvailable } from "./renderer/webgl.js";
import { LoadProblem } from "./components/topology/LoadProblem.js";
import { createLoadSequencer } from "./components/topology/snapshotLoad.js";
import { LazyTV5Panel } from "./components/topology/LazyTV5Panel.js";
import { TreemapView } from "./components/topology/TreemapView.js";
import { readMembers, type Members } from "./components/topology/ClusterMembers.js";
import { TableView } from "./components/topology/TableView.js";
import type { TdpDeltaEvent, MetricSummaryEvent } from "./tdp/types.js";
import {
  authFetch,
  getServeToken,
  missingTokenMessage,
  onServeTokenRejected,
} from "./auth/serveToken.js";
import {
  clusterEdgesUrl,
  TOPOLOGY_PROBLEM_HEADER,
  clustersUrl,
  metricsSseUrl,
  mintStreamTicket,
  topologyStreamWsUrl,
} from "./api/endpoints.js";
import { readCompatibilityNotice } from "./api/serverCompat.js";

export type ViewMode = "cluster" | "callgraph" | "treemap" | "table" | "tv5";

const VIEW_MODES: Array<{ id: ViewMode; label: string }> = [
  { id: "cluster", label: "Cluster" },
  { id: "callgraph", label: "Call-graph" },
  { id: "treemap", label: "Treemap" },
  { id: "table", label: "Table" },
  { id: "tv5", label: "3D (experimental)" },
];

/** The view buttons' border, and text on the 3D view's dark ground. */
const LIGHT_GREY = "#e5e7eb";

/** Shown while a live stream is down, so old counts and nodes are not read as current. */
export const STREAM_DOWN_NOTICE =
  "Live updates are disconnected: the counts and graph show the last data received. Reconnecting…";

// A graph mode renders into the shared Sigma container.
const GRAPH_MODES: ViewMode[] = ["cluster", "callgraph"];

// The views that draw with WebGL.
const WEBGL_MODES: ViewMode[] = ["cluster", "callgraph", "tv5"];

/** Shown when the topology routes answer 404: the server runs without --topology. */
export const TOPOLOGY_NOT_ENABLED =
  "Live topology is not enabled on this server: it answers HTTP 404 for the topology routes, " +
  "which nova serve mounts only when started with --topology.";
export const TOPOLOGY_ENABLE_COMMAND = "nova serve --experimental --topology";

/** What the server says it could not do with the graph (the values of the header). */
export const SERVER_PROBLEMS: Record<string, string> = {
  layout:
    "The server could not compute the layout. The clusters are right, but they are placed on a " +
    "plain spiral: where they stand and how close they are means nothing.",
  grouping:
    "The server could not group the graph anew. The clusters are those of the last time it " +
    "worked, or none if it never did; newer runs may be missing.",
};

/** A failed request that carries its HTTP status. */
class HttpError extends Error {
  constructor(public readonly status: number) {
    super(`HTTP ${status}`);
    this.name = "HttpError";
  }
}

/** Why the cluster graph is missing, old or incomplete. */
interface GraphProblem {
  /** `missing`: nothing loaded yet; `stale`: an earlier graph is shown; `partial`: no links. */
  kind: "missing" | "stale" | "partial";
  reason: string;
}

function graphProblemText({ kind, reason }: GraphProblem): string {
  if (kind === "missing") {
    return `Nova Dashboard error: the cluster graph could not be loaded (${reason}).`;
  }
  if (kind === "partial") {
    return (
      `The links between clusters could not be loaded (${reason}). ` +
      "The graph below shows the clusters without them."
    );
  }
  return (
    `Reload failed (${reason}). The graph below is from the last successful load ` +
    "and may not match the server."
  );
}

export default function App(): React.ReactElement {
  const containerRef = useRef<HTMLDivElement>(null);
  const rendererRef = useRef<SigmaRenderer | null>(null);
  const clientRef = useRef<TDPClient | null>(null);
  const [metrics, setMetrics] = useState<MetricSummaryEvent | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [down, setDown] = useState({ topology: false, metrics: false });
  const [notEnabled, setNotEnabled] = useState(false);
  const [mismatch, setMismatch] = useState<string | null>(null);
  const [graphProblem, setGraphProblem] = useState<GraphProblem | null>(null);
  const [graphLoading, setGraphLoading] = useState(false);
  const [serverProblem, setServerProblem] = useState<string | null>(null);
  // Counts the times the server's clusters may have changed: the list views read again.
  const [listVersion, setListVersion] = useState(0);
  const loadGraphRef = useRef<(() => void) | null>(null);
  // The cluster whose agents and links the table lists.
  const [members, setMembers] = useState<Members | null>(null);
  // Clusters the graph is to open when their frames arrive. A list asks for the same
  // frames and must leave the graph as it is.
  const openInGraph = useRef(new Set<number>());
  // Asked once: without a WebGL context the graph renderer cannot start.
  const [graphOff, setGraphOff] = useState(() => !webglAvailable());
  const [mode, setMode] = useState<ViewMode>(() => (graphOff ? "table" : "cluster"));
  // The URL hand-off (stripped from the address bar), this tab's sessionStorage copy,
  // or the dashboard's same-origin connection (#278). Read once: after a 401 the
  // module stops offering the token, and the refusal message must stay on screen.
  const [token] = useState(getServeToken);
  const modeRef = useRef(mode);
  modeRef.current = mode;

  useEffect(() => {
    if (!token) {
      setError(missingTokenMessage());
      return;
    }

    const model = new GraphologyModel();
    const client = new TDPClient();
    clientRef.current = client;

    // A 401 on any request: stop the streams (no reconnect loop on a dead token) and
    // say why. The token is not offered again on this page (#278).
    let rejected = false;
    const offRejected = onServeTokenRejected(() => {
      rejected = true;
      client.disconnect();
      setError(
        "The server refused the serve token (HTTP 401): it is out of date, for example " +
          "because nova serve restarted. Connect the dashboard again, then reopen this view " +
          "with its Topology button.",
      );
    });

    const versionRead = new AbortController();
    void readCompatibilityNotice(token, window.location.origin, versionRead.signal).then((n) => {
      if (!versionRead.signal.aborted) setMismatch(n);
    });

    // FA2 worker for layout settling
    const worker = new Worker(new URL("./graph/fa2-worker.ts", import.meta.url), { type: "module" });
    model.setFA2Worker(worker);

    let renderer: SigmaRenderer | null = null;
    if (containerRef.current && !graphOff) {
      try {
        renderer = new SigmaRenderer(containerRef.current, model);
      } catch {
        // A context the probe got but the renderer cannot use (e.g. a blocklisted
        // driver): the same fallback as no WebGL at all, never a blank page.
        renderer = null;
        setGraphOff(true);
        setMode((m) => (WEBGL_MODES.includes(m) ? "table" : m));
      }
    }
    if (renderer) {
      rendererRef.current = renderer;
      renderer.setNodeClickHandler((clusterId) => {
        if (clusterId !== null) {
          openInGraph.current.add(clusterId);
          client.sendExpandRequest(clusterId);
        }
      });
    }

    const loads = createLoadSequencer();
    let graphShown = false;
    // Changes that arrive while the clusters are read again: applied on top of the answer.
    let held: TdpDeltaEvent[] | null = null;

    /** Read the cluster layer, then the links. The shown graph is replaced on success only. */
    const loadGraph = async (): Promise<void> => {
      const ticket = loads.start();
      const again = graphShown;
      if (again) held ??= [];
      setGraphLoading(true);
      let clustersRead = false;
      let problem: GraphProblem | null = null;
      try {
        const layer = await authFetch(token, clustersUrl(window.location), {
          headers: { Accept: "application/vnd.apache.arrow.stream" },
        });
        if (!layer.ok) throw new HttpError(layer.status);
        const buf = new Uint8Array(await layer.arrayBuffer());
        if (!loads.isLatest(ticket)) return;
        if (again) model.applyDeltaBatch([{ type: "topology_reset", seq: 0 }]);
        model.applyClusterLayer(buf);
        rendererRef.current?.graphReplaced();
        clustersRead = true;
        setServerProblem(layer.headers.get(TOPOLOGY_PROBLEM_HEADER));
        graphShown = true;
        if (held !== null) {
          if (held.length > 0) model.applyDeltaBatch(held);
          held = null;
        }
        // The links need the clusters in the graph.
        const links = await authFetch(token, clusterEdgesUrl(window.location));
        if (!links.ok) throw new HttpError(links.status);
        const edges = (await links.json()) as Parameters<GraphologyModel["applyClusterEdges"]>[0];
        if (!loads.isLatest(ticket)) return;
        model.applyClusterEdges(edges);
      } catch (e: unknown) {
        if (rejected || !loads.isLatest(ticket)) return;
        // Clusters that were read show that the routes are there: then only the links are missing.
        if (e instanceof HttpError && e.status === 404 && !clustersRead) {
          // The routes are not mounted: stop the streams, which would only fail too.
          client.disconnect();
          setNotEnabled(true);
          return;
        }
        if (held !== null) {
          // The old graph stays: keep it as close to the server as the stream allows.
          if (held.length > 0) model.applyDeltaBatch(held);
          held = null;
        }
        problem = { kind: clustersRead ? "partial" : again ? "stale" : "missing", reason: String(e) };
      }
      setGraphProblem(problem);
      setGraphLoading(false);
      if (!clustersRead) return;
      if (again && modeRef.current === "callgraph") rendererRef.current?.applyLayeredLayout();
      else rendererRef.current?.fit();
    };
    loadGraphRef.current = () => void loadGraph();
    const reloadAll = (): void => {
      void loadGraph();
      setListVersion((v) => v + 1);
      setMembers((m) => (m?.status === "ready" ? { ...m, outdated: true } : m));
    };

    client.onTopologyDelta((ev: TdpDeltaEvent) => {
      // The server grouped the clusters anew. It sends no new layer, so read it; clearing
      // the graph first would leave an empty page that looks like an empty topology.
      if (ev.type === "topology_reset") reloadAll();
      else if (held !== null) held.push(ev);
      else model.applyDeltaBatch([ev]);
    });

    client.onSubgraphExpand((clusterId, nodesBatch, edgesBatch) => {
      if (openInGraph.current.delete(clusterId)) model.expandCluster(clusterId, nodesBatch, edgesBatch);
      setMembers((m) =>
        m?.clusterId === clusterId && m.status === "waiting"
          ? readMembers(clusterId, nodesBatch, edgesBatch)
          : m,
      );
    });

    client.onMetricFrame((ev: MetricSummaryEvent) => setMetrics(ev));
    let topologyWasDown = false;
    client.onStreamStatus((stream, up) => {
      setDown((d) => ({ ...d, [stream]: !up }));
      if (stream !== "topology") return;
      if (!up) {
        // What the old connection still owed never arrives.
        openInGraph.current.clear();
        setMembers((m) => (m?.status === "waiting" ? { clusterId: m.clusterId, status: "lost" } : m));
      }
      // The server replays about a minute of changes, and nothing after a restart: what was
      // missed is not known, so read the clusters again.
      if (up && topologyWasDown) reloadAll();
      topologyWasDown = !up;
    });

    void loadGraph();

    // WebSocket and EventSource cannot set a header: each connection asks for a ticket.
    client.connect(
      async () => topologyStreamWsUrl(await mintStreamTicket(token, "topology"), window.location),
      async () => metricsSseUrl(await mintStreamTicket(token, "metrics"), window.location),
    );

    return () => {
      loads.start(); // an answer that comes after this is dropped
      loadGraphRef.current = null;
      offRejected();
      versionRead.abort();
      client.disconnect();
      worker.terminate();
      renderer?.destroy();
      rendererRef.current = null;
      clientRef.current = null;
    };
  // graphOff is read at mount only: a renderer that fails to start sets it, and that
  // must not tear down and restart the streams.
  }, [token]);

  // Swap layout when moving between the two graph modes.
  useEffect(() => {
    const r = rendererRef.current;
    if (!r) return;
    if (mode === "callgraph") {
      r.applyLayeredLayout();
    } else if (mode === "cluster") {
      r.restoreForceLayout();
    }
  }, [mode]);

  // Expanding a cluster from the treemap/table jumps back to the cluster graph. Without
  // WebGL there is no graph to go to, and going there left an empty page.
  const handleSelectCluster = graphOff
    ? undefined
    : (clusterId: number): void => {
        openInGraph.current.add(clusterId);
        clientRef.current?.sendExpandRequest(clusterId);
        setMode("cluster");
      };

  const listMembers = (clusterId: number): void => {
    const sent = clientRef.current?.sendExpandRequest(clusterId) ?? false;
    setMembers({ clusterId, status: sent ? "waiting" : "unsent" });
  };

  if (notEnabled) {
    return (
      <main style={{ padding: 24, fontFamily: "monospace", color: "#374151", lineHeight: 1.6 }}>
        <PageHeading />
        <div role="note">
        <strong>{TOPOLOGY_NOT_ENABLED}</strong>
        <p style={{ margin: "12px 0 4px" }}>To enable it, restart the server on its host with:</p>
        <code>{TOPOLOGY_ENABLE_COMMAND}</code>
        <p style={{ margin: "12px 0 0" }}>
          Then reopen this view from the dashboard&apos;s Topology button.
        </p>
        </div>
      </main>
    );
  }

  if (error) {
    return (
      <main style={{ padding: 24, fontFamily: "monospace", color: "#b91c1c" }}>
        <PageHeading />
        <strong>Nova Dashboard error:</strong> {error}
        {mismatch && <p role="alert">{mismatch}</p>}
      </main>
    );
  }

  const tabBtnStyle = (id: ViewMode): React.CSSProperties => ({
    padding: "4px 14px",
    fontSize: 12,
    fontFamily: "monospace",
    background: mode === id ? "#2563eb" : "transparent",
    color: mode === id ? "#fff" : "#6b7280",
    border: "1px solid",
    borderColor: mode === id ? "#2563eb" : LIGHT_GREY,
    cursor: "pointer",
    borderRadius: 4,
  });

  const isGraph = GRAPH_MODES.includes(mode) && !graphOff;

  return (
    // The whole page is one landmark: outside it a screen reader cannot jump to the counts or the views.
    <main style={{ width: "100%", height: "100vh", display: "flex", flexDirection: "column" }}>
      {/* Top bar: metrics + view-mode switcher */}
      <div style={{
        padding: "4px 12px",
        background: "#ffffff",
        borderBottom: "1px solid #e5e7eb",
        color: "#374151",
        fontSize: 12,
        fontFamily: "monospace",
        display: "flex",
        // The body hides what does not fit, so on a phone the last views could not be reached.
        flexWrap: "wrap",
        gap: "4px 24px",
        alignItems: "center",
      }}>
        <PageHeading />
        {metrics && (
          <>
            <span>nodes: {metrics.node_count}</span>
            <span>edges: {metrics.edge_count}</span>
            <span>clusters: {metrics.cluster_count}</span>
          </>
        )}
        <div style={{ marginLeft: "auto", display: "flex", flexWrap: "wrap", gap: 4 }}>
          {VIEW_MODES.map((m) => {
            const off = graphOff && WEBGL_MODES.includes(m.id);
            return (
              <button
                key={m.id}
                style={{ ...tabBtnStyle(m.id), ...(off ? { opacity: 0.5, cursor: "not-allowed" } : {}) }}
                onClick={() => setMode(m.id)}
                disabled={off}
                title={off ? NO_WEBGL_TITLE : undefined}
                aria-pressed={mode === m.id}
              >
                {m.label}
              </button>
            );
          })}
        </div>
      </div>

      {graphOff && (
        <div
          role="status"
          style={{
            padding: "6px 12px",
            background: "#fffbeb",
            borderBottom: "1px solid #e5e7eb",
            color: "#374151",
            fontSize: 12,
            fontFamily: "monospace",
          }}
        >
          {NO_WEBGL_NOTICE}
        </div>
      )}

      {mismatch && (
        <div
          role="alert"
          style={{
            padding: "6px 12px",
            background: "#fffbeb",
            borderBottom: "1px solid #e5e7eb",
            color: "#374151",
            fontSize: 12,
            fontFamily: "monospace",
          }}
        >
          {mismatch}
        </div>
      )}

      {(down.topology || down.metrics) && (
        <div
          role="alert"
          style={{
            padding: "6px 12px",
            background: "#fef2f2",
            borderBottom: "1px solid #fecaca",
            color: "#991b1b",
            fontSize: 12,
            fontFamily: "monospace",
          }}
        >
          {STREAM_DOWN_NOTICE}
        </div>
      )}

      {/* The lists show the same clusters, so an old grouping concerns them too. */}
      {serverProblem && SERVER_PROBLEMS[serverProblem] && (serverProblem !== "layout" || isGraph) && (
        <div
          role="alert"
          style={{
            padding: "6px 12px",
            background: "#fffbeb",
            borderBottom: "1px solid #e5e7eb",
            color: "#374151",
            fontSize: 12,
            fontFamily: "monospace",
          }}
        >
          {SERVER_PROBLEMS[serverProblem]}
        </div>
      )}

      {graphProblem && isGraph && (
        <LoadProblem busy={graphLoading} onRetry={() => loadGraphRef.current?.()}>
          {graphProblemText(graphProblem)}
        </LoadProblem>
      )}

      {/* Main view area */}
      <div style={{ flex: 1, position: "relative", minHeight: 0 }}>
        {/* Shared Sigma container — used by cluster + callgraph modes */}
        <div
          ref={containerRef}
          style={{
            position: "absolute",
            inset: 0,
            background: "#f8fafc",
            display: isGraph ? "block" : "none",
          }}
          role="img"
          aria-label="Agent topology graph"
        />

        {/* Zoom controls (graph modes only) */}
        {isGraph && (
          <div style={{
            position: "absolute",
            right: 12,
            bottom: 12,
            display: "flex",
            flexDirection: "column",
            gap: 4,
            zIndex: 10,
          }}>
            <ZoomButton label="+" title="Zoom in" onClick={() => rendererRef.current?.zoomIn()} />
            <ZoomButton label="−" title="Zoom out" onClick={() => rendererRef.current?.zoomOut()} />
            <ZoomButton label="⤢" title="Fit to screen" onClick={() => rendererRef.current?.fit()} />
          </div>
        )}

        {mode === "treemap" && (
          <TreemapView token={token} onSelectCluster={handleSelectCluster} version={listVersion} />
        )}
        {mode === "table" && (
          <TableView
            token={token}
            onSelectCluster={handleSelectCluster}
            version={listVersion}
            members={members}
            onListMembers={listMembers}
            onCloseMembers={() => setMembers(null)}
          />
        )}
        {mode === "tv5" && !graphOff && (
          <div style={{ position: "absolute", inset: 0, background: "#111827", color: LIGHT_GREY }}>
            <LazyTV5Panel token={token} />
          </div>
        )}
      </div>
    </main>
  );
}

/** The page's one h1: a screen reader's heading list names the page whatever the view. */
function PageHeading(): React.ReactElement {
  return <h1 style={{ margin: 0, fontSize: 12, fontWeight: 700, lineHeight: "inherit" }}>Live topology</h1>;
}

function ZoomButton(props: { label: string; title: string; onClick: () => void }): React.ReactElement {
  return (
    <button
      title={props.title}
      aria-label={props.title}
      onClick={props.onClick}
      style={{
        width: 32,
        height: 32,
        fontSize: 16,
        fontFamily: "monospace",
        background: "#ffffff",
        color: "#374151",
        border: "1px solid #e5e7eb",
        borderRadius: 4,
        cursor: "pointer",
        boxShadow: "0 1px 2px rgba(0,0,0,0.08)",
      }}
    >
      {props.label}
    </button>
  );
}
