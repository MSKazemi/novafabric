/**
 * TV5Panel — 3D Three.js topology view using react-three-fiber.
 * Activated when nova serve is started with --tv5 flag.
 */
import React, { useEffect, useMemo, useRef, useState } from "react";
import { Canvas } from "@react-three/fiber";
import { OrbitControls, Text } from "@react-three/drei";
import { TimeSlider } from "./TimeSlider.js";
import { useTV5Store } from "./tv5Store.js";
import { authFetch } from "../../auth/serveToken.js";
import { mintStreamTicket, TOPOLOGY_PROBLEM_HEADER, tv5WsUrl } from "../../api/endpoints.js";
import { LABEL_FONT_URL } from "./labelFont.js";
import { createLoadSequencer, fetchTv5Snapshot, snapshotFailureText } from "./snapshotLoad.js";
import { nodeShape, shapeLegend, type NodeShape } from "./nodeShapes.js";

/** Health color encoding: p99 latency → hue */
export function latencyToColor(p99Ms: number): string {
  if (p99Ms <= 50) return "#22c55e"; // green
  if (p99Ms <= 200) return "#eab308"; // yellow
  return "#ef4444"; // red
}

export interface NodeData {
  id: string;
  type: "agent" | "model" | "tool" | "compute_node";
  position: [number, number, number];
  p99LatencyMs?: number;
  errorRate?: number;
  label?: string;
}

export interface EdgeData {
  srcIdx: number;
  dstIdx: number;
}

/** Most nodes drawn in the 3D view: each is its own mesh, so more would freeze the page. */
export const MAX_DRAWN_NODES = 2000;

interface TV5SceneProps {
  nodes: NodeData[];
  edges: EdgeData[];
  selectedNodeId: string | null;
  onNodeClick?: (nodeId: string) => void;
}

const NODE_COLORS: Record<string, string> = {
  run: "#38bdf8",
  agent: "#6366f1",
  model: "#8b5cf6",
  tool: "#f59e0b",
  compute_node: "#10b981",
};

function nodeColor(node: NodeData): string {
  if (node.p99LatencyMs !== undefined) return latencyToColor(node.p99LatencyMs);
  return NODE_COLORS[node.type] ?? "#60a5fa";
}

function NodeGeometry({ shape }: { shape: NodeShape }) {
  switch (shape) {
    case "box":
      return <boxGeometry args={[8, 8, 8]} />;
    case "octahedron":
      return <octahedronGeometry args={[7]} />;
    case "cone":
      return <coneGeometry args={[5, 11, 16]} />;
    case "torus":
      return <torusGeometry args={[4, 1.6, 8, 24]} />;
    case "tetrahedron":
      return <tetrahedronGeometry args={[7]} />;
    default:
      return <sphereGeometry args={[5, 16, 16]} />;
  }
}

/** One node; its label is shown only when hovered or selected (declutter). */
function NodeMesh({
  node,
  showLabel,
  onNodeClick,
  onHover,
}: {
  node: NodeData;
  showLabel: boolean;
  onNodeClick?: (id: string) => void;
  onHover: (id: string | null) => void;
}) {
  const color = nodeColor(node);
  const shortLabel = `${(node.label ?? node.id).split("/").pop() ?? node.id} (${node.type})`;
  return (
    <group position={node.position}>
      <mesh
        onClick={(e) => {
          e.stopPropagation();
          onNodeClick?.(node.id);
        }}
        onPointerOver={(e) => {
          e.stopPropagation();
          onHover(node.id);
        }}
        onPointerOut={() => onHover(null)}
      >
        <NodeGeometry shape={nodeShape(node.type)} />
        <meshBasicMaterial color={color} />
      </mesh>
      {showLabel && (
        <Text
          font={LABEL_FONT_URL}
          position={[0, 8, 0]}
          fontSize={4}
          color="#e2e8f0"
          anchorX="center"
          anchorY="bottom"
          renderOrder={1}
        >
          {shortLabel}
        </Text>
      )}
    </group>
  );
}

/** Renders all nodes; labels are decluttered — only the hovered or selected
 *  node shows its label, instead of all N labels at once. */
function NodeMeshes({
  nodes,
  selectedNodeId,
  onNodeClick,
}: {
  nodes: NodeData[];
  selectedNodeId: string | null;
  onNodeClick?: (id: string) => void;
}) {
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  return (
    <>
      {nodes.map((node) => (
        <NodeMesh
          key={node.id}
          node={node}
          showLabel={node.id === hoveredId || node.id === selectedNodeId}
          onNodeClick={onNodeClick}
          onHover={setHoveredId}
        />
      ))}
    </>
  );
}

/** Renders all edges as a single LineSegments geometry. */
function EdgeLines({ nodes, edges }: { nodes: NodeData[]; edges: EdgeData[] }) {
  const points = useMemo(() => {
    const pts: number[] = [];
    for (const e of edges) {
      const src = nodes[e.srcIdx];
      const dst = nodes[e.dstIdx];
      if (src && dst) {
        pts.push(...src.position, ...dst.position);
      }
    }
    return new Float32Array(pts);
  }, [nodes, edges]);

  return (
    <lineSegments>
      <bufferGeometry>
        <bufferAttribute attach="attributes-position" args={[points, 3]} />
      </bufferGeometry>
      <lineBasicMaterial color="#60a5fa" transparent opacity={0.6} />
    </lineSegments>
  );
}

/** Main TV-5 3D scene. */
function TV5Scene({ nodes, edges, selectedNodeId, onNodeClick }: TV5SceneProps) {
  return (
    <>
      <NodeMeshes nodes={nodes} selectedNodeId={selectedNodeId} onNodeClick={onNodeClick} />
      <EdgeLines nodes={nodes} edges={edges} />
      <OrbitControls makeDefault />
    </>
  );
}

interface SnapshotWindow {
  windowId: string;
  timestamp: number;
  tier: string;
}

export const LAYOUT_FAILED =
  "The server could not lay out the newest graph in 3D: the windows here are older than it.";

/** TV-5 panel with time-slider and 3D canvas. */
export function TV5Panel({ token }: { token: string }) {
  const [nodes, setNodes] = useState<NodeData[]>([]);
  const [edges, setEdges] = useState<EdgeData[]>([]);
  const [windows, setWindows] = useState<SnapshotWindow[]>([]);
  const [wsConnected, setWsConnected] = useState(false);
  // Panel-level failures (window list, WebGL); a snapshot failure is kept apart so a
  // later good snapshot clears it without hiding these.
  const [error, setError] = useState<string | null>(null);
  const [contextLost, setContextLost] = useState(false);
  // The live connection closed or could not be opened: a new window will not show itself.
  const [liveDown, setLiveDown] = useState(false);
  // Each retry reads the window list and opens the live connection again.
  const [attempt, setAttempt] = useState(0);
  const [retrying, setRetrying] = useState(false);
  // The server could not lay the graph out: the newest window is older than the graph.
  const [layoutFailed, setLayoutFailed] = useState(false);
  const [snapshotError, setSnapshotError] = useState<string | null>(null);
  // The window whose graph is on the canvas — not necessarily the one selected, when the
  // selected one failed to load.
  const [shownWindowId, setShownWindowId] = useState<string | null>(null);
  // False until the first read has an answer: an unanswered read is not "no data".
  const [settled, setSettled] = useState(false);
  const shownRef = useRef<string | null>(null);
  const [loads] = useState(createLoadSequencer);

  // Cross-panel state from zustand store
  const selectedNodeId = useTV5Store((s) => s.selectedNodeId);
  const setSelectedNode = useTV5Store((s) => s.setSelectedNode);
  const selectedWindowId = useTV5Store((s) => s.selectedWindowId);
  const setSelectedWindow = useTV5Store((s) => s.setSelectedWindow);

  const loadSnapshot = async (windowId: string) => {
    const ticket = loads.start();
    try {
      const snapshot = await fetchTv5Snapshot((url, init) => authFetch(token, url, init), windowId);
      if (!loads.isLatest(ticket)) return; // a newer load was started meanwhile
      applySnapshot(snapshot);
      shownRef.current = windowId;
      setShownWindowId(windowId);
      setSnapshotError(null);
    } catch (e) {
      if (!loads.isLatest(ticket)) return;
      setSnapshotError(snapshotFailureText(windowId, e, shownRef.current));
    }
    setSettled(true);
    setRetrying(false);
  };

  const applySnapshot = (snapshot: Record<string, unknown>) => {
    const positions = (snapshot.positions ?? {}) as Record<string, number[]>;
    const nodeTypes = (snapshot.node_types ?? {}) as Record<string, string>;
    const newNodes: NodeData[] = Object.entries(positions).map(([id, pos]) => ({
      id,
      type: (nodeTypes[id] as NodeData["type"]) ?? "agent",
      position: pos as [number, number, number],
      label: id,
    }));
    setNodes(newNodes);

    // Build an index from node ID to position in the newNodes array
    const nodeIndex: Record<string, number> = {};
    newNodes.forEach((n, i) => {
      nodeIndex[n.id] = i;
    });

    // Parse edges from snapshot: [[src_id, dst_id], ...]
    const rawEdges = (snapshot.edges ?? []) as [string, string][];
    const newEdges: EdgeData[] = rawEdges
      .map(([src, dst]) => ({
        srcIdx: nodeIndex[src] ?? -1,
        dstIdx: nodeIndex[dst] ?? -1,
      }))
      .filter((e) => e.srcIdx !== -1 && e.dstIdx !== -1);
    setEdges(newEdges);
  };

  // Fetch available windows on mount and on a retry
  useEffect(() => {
    let cancelled = false;
    authFetch(token, "/api/tv5/windows")
      .then((r) => {
        if (r.status === 404) {
          throw new Error("TV-5 router not mounted — restart the server (--topology implies --tv5 in v0.42+)");
        }
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        if (!cancelled) setLayoutFailed(r.headers.has(TOPOLOGY_PROBLEM_HEADER));
        return r.json();
      })
      .then((ws: unknown) => {
        if (!Array.isArray(ws)) throw new Error("window list is not a list");
        if (cancelled) return;
        setError(null);
        const windowList = ws as SnapshotWindow[];
        setWindows(windowList);
        // The pin outlives this panel (store), so reopening must load the pinned
        // window, not the newest under a slider that still points at the pinned one.
        const pinned = useTV5Store.getState().selectedWindowId;
        const stillListed = windowList.some((w) => w.windowId === pinned);
        if (pinned !== null && !stillListed) setSelectedWindow(null);
        const first = stillListed ? pinned : windowList[0]?.windowId;
        if (first) {
          void loadSnapshot(first);
        } else {
          setSettled(true);
          setSnapshotError(null);
          setRetrying(false);
        }
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        setError(String(e));
        setRetrying(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attempt]);

  // WebSocket connection for live updates
  useEffect(() => {
    let ws: WebSocket | null = null;
    let cancelled = false;
    const lost = () => {
      if (cancelled) return; // closed here, to open the next one
      setWsConnected(false);
      setLiveDown(true);
    };
    const open = (url: string) => {
      if (cancelled) return;
      const socket = new WebSocket(url);
      ws = socket;
      socket.onopen = () => {
        setWsConnected(true);
        setLiveDown(false);
        socket.send(JSON.stringify({ type: "subscribe", topologyId: "default" }));
      };
      socket.onmessage = (e) => {
        try {
          const msg = JSON.parse(e.data as string) as {
            type: string;
            windowId?: string;
          };
          if (msg.type === "layout_failed") setLayoutFailed(true);
          if (msg.type === "snapshot" && msg.windowId) {
            setLayoutFailed(false);
            // Only auto-load if we are in live mode (no window pinned)
            if (selectedWindowId === null) {
              void loadSnapshot(msg.windowId);
            }
          }
        } catch {
          // ignore malformed messages
        }
      };
      socket.onclose = lost;
    };
    mintStreamTicket(token, "tv5").then(
      (ticket) => open(tv5WsUrl(ticket, location)),
      lost,
    );
    return () => {
      cancelled = true;
      ws?.close();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedWindowId, attempt]);

  // Handle window selection from the TimeSlider
  const handleWindowSelect = (windowId: string) => {
    setSelectedWindow(windowId);
    void loadSnapshot(windowId);
  };

  // Resume live mode: clear the pinned window so WS messages auto-advance, and read the
  // window list again. Until the next message the old pinned window stayed under "live".
  const handleLiveModeResume = () => {
    setSelectedWindow(null);
    setAttempt((n) => n + 1);
  };

  const drawnNodes = useMemo(() => nodes.slice(0, MAX_DRAWN_NODES), [nodes]);
  const legend = useMemo(() => shapeLegend(drawnNodes.map((n) => n.type)), [drawnNodes]);
  const selectedKind = nodes.find((n) => n.id === selectedNodeId)?.type;
  const shownError =
    [error, snapshotError, contextLost && "WebGL context lost — reload the page"]
      .filter(Boolean)
      .join(" · ") || null;
  const retry = () => {
    setRetrying(true);
    setAttempt((n) => n + 1);
  };
  const retryButton = (
    <button type="button" onClick={retry} disabled={retrying} style={{ marginLeft: 8, fontSize: 12 }}>
      {retrying ? "Retrying…" : "Retry"}
    </button>
  );

  // Split windows by tier for TimeSlider
  const fineWindows = windows.filter((w) => w.tier === "fine");
  const coarseWindows = windows.filter((w) => w.tier === "coarse");

  return (
    <div
      style={{
        width: "100%",
        height: "100%",
        display: "flex",
        flexDirection: "column",
        background: "#0f172a",
      }}
    >
      {/* Header */}
      <div
        style={{
          padding: "8px 16px",
          background: "#1e293b",
          display: "flex",
          alignItems: "center",
          gap: "12px",
          borderBottom: "1px solid #334155",
          flexShrink: 0,
        }}
      >
        <span style={{ color: "#94a3b8", fontSize: "12px" }}>
          TV-5 3D View{" "}
          <span role="img" aria-label={wsConnected ? "live feed connected" : "live feed not connected"}>
            {wsConnected ? "●" : "○"}
          </span>
          {legend && ` · ${legend}`}
        </span>
        {shownWindowId && (
          <span style={{ color: "#94a3b8", fontSize: "12px" }}>
            Showing window {shownWindowId}
          </span>
        )}
        {nodes.length > MAX_DRAWN_NODES && (
          <span role="status" style={{ color: "#eab308", fontSize: "12px" }}>
            Drawing {MAX_DRAWN_NODES} of {nodes.length} nodes
          </span>
        )}
        {selectedNodeId && (
          <span style={{ color: "#60a5fa", fontSize: "12px" }}>
            Selected: {selectedNodeId}{selectedKind && ` (${selectedKind})`}
          </span>
        )}
        {layoutFailed && (
          <span role="alert" style={{ color: "#eab308", fontSize: "12px" }}>
            {LAYOUT_FAILED}
          </span>
        )}
        {liveDown && (
          <span role="status" style={{ color: "#eab308", fontSize: "12px" }}>
            Live updates are disconnected: a newer window is not shown by itself.
            {!error && !snapshotError && retryButton}
          </span>
        )}
      </div>

      {/* 3D Canvas */}
      <div style={{ flex: 1, position: "relative", minHeight: 0 }}>
        {shownError && (
          <div
            role="alert"
            style={{
              position: "absolute",
              top: 8,
              right: 8,
              background: "#7f1d1d",
              color: "#fca5a5",
              padding: "4px 8px",
              borderRadius: 4,
              fontSize: 12,
              zIndex: 10,
            }}
          >
            <span>{shownError}</span>
            {(error || snapshotError) && retryButton}
          </div>
        )}
        {nodes.length === 0 ? (
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              height: "100%",
              color: "#9ca3af",
            }}
          >
            {shownError
              ? null
              : settled
                ? "No snapshot data yet — trigger a run or call /api/topology/seed"
                : "Loading snapshot…"}
          </div>
        ) : (
          <Canvas
            camera={{ position: [0, 0, 200], fov: 60 }}
            onCreated={({ gl }) => {
              gl.setClearColor("#0f172a", 1);
              gl.domElement.addEventListener("webglcontextlost", () => {
                setContextLost(true);
              });
            }}
          >
            <TV5Scene
              nodes={drawnNodes}
              edges={edges}
              selectedNodeId={selectedNodeId}
              onNodeClick={setSelectedNode}
            />
          </Canvas>
        )}
      </div>

      {/* Animated TimeSlider — only shown when there are snapshot windows */}
      {(fineWindows.length > 0 || coarseWindows.length > 0) && (
        <TimeSlider
          fineWindows={fineWindows}
          coarseWindows={coarseWindows}
          selectedWindowId={selectedWindowId}
          isLive={wsConnected && selectedWindowId === null}
          onWindowSelect={handleWindowSelect}
          onLiveModeResume={handleLiveModeResume}
        />
      )}
    </div>
  );
}
