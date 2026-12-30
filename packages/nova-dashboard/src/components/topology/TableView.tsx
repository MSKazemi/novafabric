/**
 * TableView — the anti-hairball. Exact, sortable, searchable cluster list.
 *
 * Reads /topology/cluster-list (plain JSON). Clicking a row, or its button, asks the
 * parent to expand that cluster (and typically switch to the cluster graph view). The
 * other button lists the cluster's agents and links here, as tables.
 */

import { useMemo, useRef, useState } from "react";
import {
  filterClusters,
  MAX_DRAWN_CLUSTERS,
  sortClusters,
  type SortDir,
  type SortKey,
} from "../../views/clusterTable.js";
import { ClusterMembers, type Members } from "./ClusterMembers.js";
import { LoadProblem } from "./LoadProblem.js";
import { clusterListProblem, useClusterList } from "./useClusterList.js";

interface Props {
  token: string;
  /** Omitted when there is no graph to open a cluster in: the rows are then plain text. */
  onSelectCluster?: (clusterId: number) => void;
  /** A new value reads the list again (the server's clusters changed). */
  version?: number;
  /** Ask for one cluster's agents and links; without it the rows offer no list. */
  onListMembers?: (clusterId: number) => void;
  onCloseMembers?: () => void;
  members?: Members | null;
}

const COLUMNS: Array<{ key: SortKey; label: string }> = [
  { key: "cluster_id", label: "cluster" },
  { key: "agent_count", label: "agents" },
  { key: "inter_cluster_edges", label: "inter-cluster edges" },
];

/** A button that looks like the text it stands in, with the browser's focus ring kept. */
const PLAIN_BUTTON: React.CSSProperties = {
  padding: 0,
  border: "none",
  background: "none",
  font: "inherit",
  color: "inherit",
  cursor: "pointer",
};

export function TableView({
  token,
  onSelectCluster,
  version,
  onListMembers,
  onCloseMembers,
  members,
}: Props): React.ReactElement {
  const page = useRef<HTMLDivElement>(null);
  const [focusRequest, setFocusRequest] = useState(0);
  const list = useClusterList(token, version);
  const { rows, error, loading, reload } = list;
  const problem = clusterListProblem(list);
  const [query, setQuery] = useState("");
  const [sortKey, setSortKey] = useState<SortKey>("agent_count");
  const [sortDir, setSortDir] = useState<SortDir>("desc");

  const view = useMemo(
    () => sortClusters(filterClusters(rows ?? [], query), sortKey, sortDir),
    [rows, query, sortKey, sortDir],
  );

  const toggleSort = (key: SortKey): void => {
    if (key === sortKey) {
      setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    } else {
      setSortKey(key);
      setSortDir("desc");
    }
  };

  /** Close the list and give focus back to its row, or to the filter if the row is gone. */
  const closeMembers = (clusterId: number): void => {
    const opener = page.current?.querySelector<HTMLElement>(`[data-members-of="${clusterId}"]`);
    (opener ?? page.current?.querySelector<HTMLElement>('input[type="search"]'))?.focus();
    onCloseMembers?.();
  };

  const th: React.CSSProperties = {
    textAlign: "left",
    padding: "6px 12px",
    borderBottom: "2px solid #e5e7eb",
  };
  const td: React.CSSProperties = { padding: "5px 12px", borderBottom: "1px solid #f1f5f9" };

  return (
    <div ref={page} style={{ width: "100%", height: "100%", overflow: "auto", background: "#fff", fontFamily: "monospace", fontSize: 12 }}>
      <div style={{ padding: 12 }}>
        <input
          type="search"
          placeholder="filter clusters…"
          aria-label="Filter clusters"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          style={{ padding: "4px 8px", fontFamily: "monospace", fontSize: 12, width: 220, border: "1px solid #e5e7eb", borderRadius: 4 }}
        />
        <span style={{ marginLeft: 12, color: "#6b7280" }}>
          {rows === null ? (error ? "cluster list not loaded" : "loading…") : `${view.length} clusters`}
          {view.length > MAX_DRAWN_CLUSTERS &&
            ` — showing the first ${MAX_DRAWN_CLUSTERS}; sort or filter to reach the rest`}
        </span>
        {!problem && (
          <button
            type="button"
            onClick={reload}
            disabled={loading}
            style={{ marginLeft: 12, fontFamily: "monospace", fontSize: 12 }}
          >
            Refresh
          </button>
        )}
      </div>
      {problem && (
        <LoadProblem busy={loading} onRetry={reload}>
          {problem}
        </LoadProblem>
      )}
      {members && onListMembers && (
        <ClusterMembers
          token={token}
          members={members}
          focusRequest={focusRequest}
          onList={onListMembers}
          onClose={() => closeMembers(members.clusterId)}
        />
      )}
      <table style={{ borderCollapse: "collapse", width: "100%" }}>
        <thead>
          <tr>
            {COLUMNS.map((c) => (
              <th
                key={c.key}
                style={th}
                aria-sort={sortKey !== c.key ? undefined : sortDir === "asc" ? "ascending" : "descending"}
              >
                <button type="button" style={PLAIN_BUTTON} onClick={() => toggleSort(c.key)}>
                  {c.label}
                  {sortKey === c.key && <span aria-hidden="true">{sortDir === "asc" ? " ▲" : " ▼"}</span>}
                </button>
              </th>
            ))}
            {onListMembers && <th style={th}>inside the cluster</th>}
          </tr>
        </thead>
        <tbody>
          {view.slice(0, MAX_DRAWN_CLUSTERS).map((r) => (
            <tr
              key={r.cluster_id}
              style={onSelectCluster && { cursor: "pointer" }}
              onClick={onSelectCluster && (() => onSelectCluster(r.cluster_id))}
            >
              <td style={td}>
                {onSelectCluster ? (
                  // The row's own handler answers the click: this is for the keyboard.
                  <button type="button" style={PLAIN_BUTTON} title="Open in the cluster graph">
                    cluster {r.cluster_id}
                  </button>
                ) : (
                  `cluster ${r.cluster_id}`
                )}
              </td>
              <td style={td}>{r.agent_count}</td>
              <td style={td}>{r.inter_cluster_edges}</td>
              {onListMembers && (
                <td style={td}>
                  <button
                    type="button"
                    data-members-of={r.cluster_id}
                    aria-label={`list agents and links of cluster ${r.cluster_id}`}
                    style={{ fontFamily: "monospace", fontSize: 12 }}
                    onClick={(e) => {
                      e.stopPropagation(); // the row opens the graph: this stays in the table
                      setFocusRequest((n) => n + 1);
                      onListMembers(r.cluster_id);
                    }}
                  >
                    list agents and links
                  </button>
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
