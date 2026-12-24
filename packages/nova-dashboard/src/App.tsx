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
 *   tv5       — experimental 3D view (Three.js); kept, not default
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
import { TV5Panel } from "./components/topology/TV5Panel.js";
import { TreemapView } from "./components/topology/TreemapView.js";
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

/** A failed request that carries its HTTP status. */
class HttpError extends Error {
  constructor(public readonly status: number) {
    super(`HTTP ${status}`);
    this.name = "HttpError";
  }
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
  // Asked once: without a WebGL context the graph renderer cannot start.
  const [graphOff, setGraphOff] = useState(() => !webglAvailable());
  const [mode, setMode] = useState<ViewMode>(() => (graphOff ? "table" : "cluster"));
  // The URL hand-off (stripped from the address bar), this tab's sessionStorage copy,
  // or the dashboard's same-origin connection (#278). Read once: after a 401 the
  // module stops offering the token, and the refusal message must stay on screen.
  const [token] = useState(getServeToken);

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
          client.sendExpandRequest(clusterId);
        }
      });
    }

    client.onTopologyDelta((ev: TdpDeltaEvent) => {
      model.applyDeltaBatch([ev]);
    });

    client.onSubgraphExpand((clusterId, nodesBatch, edgesBatch) => {
      model.expandCluster(clusterId, nodesBatch, edgesBatch);
    });

    client.onMetricFrame((ev: MetricSummaryEvent) => setMetrics(ev));
    client.onStreamStatus((stream, up) => setDown((d) => ({ ...d, [stream]: !up })));

    // Fetch initial cluster layer, then inter-cluster edges
    void authFetch(token, clustersUrl(window.location), {
      headers: { Accept: "application/vnd.apache.arrow.stream" },
    })
      .then((r) => {
        if (!r.ok) throw new HttpError(r.status);
        return r.arrayBuffer();
      })
      .then((buf) => {
        model.applyClusterLayer(new Uint8Array(buf));
        // Fetch inter-cluster edges after cluster nodes exist in graph
        return authFetch(token, clusterEdgesUrl(window.location));
      })
      .then((r) => {
        if (!r.ok) throw new HttpError(r.status);
        return r.json();
      })
      .then((edges) => {
        model.applyClusterEdges(
          edges as Array<{ source_cluster: number; target_cluster: number; count: number }>,
        );
        rendererRef.current?.fit();
      })
      .catch((e: unknown) => {
        if (rejected) return;
        if (e instanceof HttpError && e.status === 404) {
          // The routes are not mounted: stop the streams, which would only fail too.
          client.disconnect();
          setNotEnabled(true);
          return;
        }
        setError(String(e));
      });

    // WebSocket and EventSource cannot set a header: each connection asks for a ticket.
    client.connect(
      async () => topologyStreamWsUrl(await mintStreamTicket(token, "topology"), window.location),
      async () => metricsSseUrl(await mintStreamTicket(token, "metrics"), window.location),
    );

    return () => {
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

  // Expanding a cluster from the treemap/table jumps back to the cluster graph.
  const handleSelectCluster = (clusterId: number): void => {
    clientRef.current?.sendExpandRequest(clusterId);
    setMode("cluster");
  };

  if (notEnabled) {
    return (
      <div role="note" style={{ padding: 24, fontFamily: "monospace", color: "#374151", lineHeight: 1.6 }}>
        <strong>{TOPOLOGY_NOT_ENABLED}</strong>
        <p style={{ margin: "12px 0 4px" }}>To enable it, restart the server on its host with:</p>
        <code>{TOPOLOGY_ENABLE_COMMAND}</code>
        <p style={{ margin: "12px 0 0" }}>
          Then reopen this view from the dashboard&apos;s Topology button.
        </p>
      </div>
    );
  }

  if (error) {
    return (
      <div style={{ padding: 24, fontFamily: "monospace", color: "#e55" }}>
        <strong>Nova Dashboard error:</strong> {error}
        {mismatch && <p role="alert">{mismatch}</p>}
      </div>
    );
  }

  const tabBtnStyle = (id: ViewMode): React.CSSProperties => ({
    padding: "4px 14px",
    fontSize: 12,
    fontFamily: "monospace",
    background: mode === id ? "#3b82f6" : "transparent",
    color: mode === id ? "#fff" : "#6b7280",
    border: "1px solid",
    borderColor: mode === id ? "#3b82f6" : "#e5e7eb",
    cursor: "pointer",
    borderRadius: 4,
  });

  const isGraph = GRAPH_MODES.includes(mode) && !graphOff;

  return (
    <div style={{ width: "100vw", height: "100vh", display: "flex", flexDirection: "column" }}>
      {/* Top bar: metrics + view-mode switcher */}
      <div style={{
        padding: "4px 12px",
        background: "#ffffff",
        borderBottom: "1px solid #e5e7eb",
        color: "#374151",
        fontSize: 12,
        fontFamily: "monospace",
        display: "flex",
        gap: 24,
        alignItems: "center",
      }}>
        {metrics && (
          <>
            <span>nodes: {metrics.node_count}</span>
            <span>edges: {metrics.edge_count}</span>
            <span>clusters: {metrics.cluster_count}</span>
          </>
        )}
        <div style={{ marginLeft: "auto", display: "flex", gap: 4 }}>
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
          <TreemapView token={token} onSelectCluster={handleSelectCluster} />
        )}
        {mode === "table" && (
          <TableView token={token} onSelectCluster={handleSelectCluster} />
        )}
        {mode === "tv5" && !graphOff && (
          <div style={{ position: "absolute", inset: 0, background: "#111827" }}>
            <TV5Panel token={token} />
          </div>
        )}
      </div>
    </div>
  );
}

function ZoomButton(props: { label: string; title: string; onClick: () => void }): React.ReactElement {
  return (
    <button
      title={props.title}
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
