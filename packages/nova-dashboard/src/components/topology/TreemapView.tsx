/**
 * TreemapView — cluster sizes at a glance.
 *
 * Each rectangle's area is proportional to the cluster's agent count, so the
 * big clusters are immediately obvious. Clicking a cell asks the parent to
 * expand that cluster (and typically switch to the cluster graph view).
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { computeTreemap } from "../../views/treemap.js";
import { MAX_DRAWN_CLUSTERS, sortClusters } from "../../views/clusterTable.js";
import { LoadProblem } from "./LoadProblem.js";
import { clusterListProblem, useClusterList } from "./useClusterList.js";

interface Props {
  token: string;
  /** Omitted when there is no graph to open a cluster in. */
  onSelectCluster?: (clusterId: number) => void;
  /** A new value reads the list again (the server's clusters changed). */
  version?: number;
}

function cellColor(agentCount: number): string {
  if (agentCount <= 1) return "#cbd5e1";
  if (agentCount < 10) return "#93c5fd";
  if (agentCount < 50) return "#2563eb"; // white label: 4.5:1 or more
  return "#1d4ed8";
}

export function TreemapView({ token, onSelectCluster, version }: Props): React.ReactElement {
  const ref = useRef<HTMLDivElement>(null);
  const list = useClusterList(token, version);
  const { rows, error, loading, reload } = list;
  const problem = clusterListProblem(list);
  const [size, setSize] = useState({ w: 800, h: 600 });

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() => {
      setSize({ w: el.clientWidth, h: el.clientHeight });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const cells = useMemo(
    () =>
      computeTreemap(
        sortClusters(rows ?? [], "agent_count", "desc").slice(0, MAX_DRAWN_CLUSTERS),
        size.w,
        size.h,
      ),
    [rows, size.w, size.h],
  );
  const notDrawn = Math.max(0, (rows?.length ?? 0) - MAX_DRAWN_CLUSTERS);

  return (
    <div ref={ref} style={{ width: "100%", height: "100%", position: "relative", background: "#f8fafc" }}>
      {problem && (
        <div style={{ position: rows === null ? "static" : "absolute", top: 0, left: 0, right: 0 }}>
          <LoadProblem busy={loading} onRetry={reload}>
            {problem}
          </LoadProblem>
        </div>
      )}
      {!error && rows === null && (
        <div style={{ padding: 16, color: "#6b7280", fontFamily: "monospace" }}>
          Loading clusters…
        </div>
      )}
      {notDrawn > 0 && (
        <div
          role="status"
          style={{ position: "absolute", left: 8, bottom: 8, padding: "2px 8px", background: "#fffbeb", color: "#374151", fontFamily: "monospace", fontSize: 12 }}
        >
          Showing the {MAX_DRAWN_CLUSTERS} largest clusters; {notDrawn} more are in the Table view.
        </div>
      )}
      {!error && rows?.length === 0 && (
        <div style={{ padding: 16, color: "#6b7280", fontFamily: "monospace" }}>
          No clusters yet.
        </div>
      )}
      {/* Hundreds of cells would be hundreds of Tab stops: the table is the way by keyboard. */}
      <svg
        width={size.w}
        height={size.h}
        style={{ display: "block" }}
        role="img"
        aria-label="Cluster sizes. The Table view lists the same clusters and works with the keyboard."
      >
        {cells.map((c) => {
          const w = c.x1 - c.x0;
          const h = c.y1 - c.y0;
          const showLabel = w > 56 && h > 24;
          return (
            <g
              key={c.cluster_id}
              transform={`translate(${c.x0},${c.y0})`}
              style={onSelectCluster && { cursor: "pointer" }}
              onClick={onSelectCluster && (() => onSelectCluster(c.cluster_id))}
            >
              {/* A small cell has no room for its label. */}
              <title>{`cluster ${c.cluster_id} (${c.agent_count})`}</title>
              <rect
                width={w}
                height={h}
                fill={cellColor(c.agent_count)}
                stroke="#ffffff"
                strokeWidth={1}
                rx={3}
              />
              {showLabel && (
                <text
                  x={6}
                  y={16}
                  fontSize={11}
                  fontFamily="monospace"
                  fill={c.agent_count >= 10 ? "#ffffff" : "#1e293b"}
                >
                  {`cluster ${c.cluster_id} (${c.agent_count})`}
                </text>
              )}
            </g>
          );
        })}
      </svg>
    </div>
  );
}
