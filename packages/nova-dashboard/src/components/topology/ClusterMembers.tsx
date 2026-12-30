/**
 * The agents and links of one cluster as tables: the text form of what the graph draws,
 * for a reader who cannot use the canvas and for a browser without WebGL.
 *
 * The agents and the links between them are the frames that expanding a cluster sends.
 * The links to other clusters are the counts of /topology/cluster-edges. A list is what
 * was there when it was read: it does not change under the reader, so a screen reader
 * hears one announcement per list and nothing for the live changes after it.
 */

import { tableFromIPC } from "apache-arrow";
import { useEffect, useRef, useState } from "react";

import { clusterEdgesUrl } from "../../api/endpoints.js";
import { authFetch } from "../../auth/serveToken.js";

/** Most rows of one table drawn at once. */
export const MAX_LISTED_MEMBERS = 500;

export type Members = { clusterId: number } & (
  | { status: "waiting" | "unsent" | "lost" | "unreadable" }
  | {
      status: "ready";
      /** The clusters were read again since: this number may now name another cluster. */
      outdated: boolean;
      agents: string[][];
      agentCount: number;
      links: string[][];
      linkCount: number;
    }
);

function rowsOf(ipc: Uint8Array, columns: string[]): { rows: string[][]; count: number } {
  const table = tableFromIPC(ipc);
  const read = columns.map((name) => table.getChild(name));
  const rows = Array.from({ length: Math.min(table.numRows, MAX_LISTED_MEMBERS) }, (_, i) =>
    read.map((column) => String(column?.get(i) ?? "")),
  );
  return { rows, count: table.numRows };
}

export function readMembers(clusterId: number, nodesIpc: Uint8Array, edgesIpc: Uint8Array): Members {
  try {
    const agents = rowsOf(nodesIpc, ["node_id", "agent_type", "status"]);
    const links = rowsOf(edgesIpc, ["source_id", "target_id", "edge_type"]);
    return {
      clusterId,
      status: "ready",
      outdated: false,
      agents: agents.rows,
      agentCount: agents.count,
      links: links.rows,
      linkCount: links.count,
    };
  } catch {
    return { clusterId, status: "unreadable" };
  }
}

const counted = (n: number, noun: string): string => `${n} ${noun}${n === 1 ? "" : "s"}`;

function sentence(members: Members): string {
  const cluster = `cluster ${members.clusterId}`;
  switch (members.status) {
    case "waiting":
      return `Reading ${cluster}…`;
    case "unsent":
      return `The request for ${cluster} was not sent: the connection to the server is down.`;
    case "lost":
      return `The connection dropped before the answer came for ${cluster}.`;
    case "unreadable":
      return `The answer for ${cluster} could not be read.`;
    case "ready": {
      const what =
        `Cluster ${members.clusterId}: ${counted(members.agentCount, "agent")} and ` +
        `${counted(members.linkCount, "link")} between them`;
      return members.outdated
        ? `${what}, from before: the clusters were read again since. List them again.`
        : `${what}.`;
    }
  }
}

type ClusterLink = { source_cluster: number; target_cluster: number; count: number };
/** The links that leave or reach the cluster, or why they are not known. */
type Outside = string[] | { problem: string } | null;

function useLinksOutside(token: string, members: Members): Outside {
  const [outside, setOutside] = useState<Outside>(null);
  useEffect(() => {
    let dropped = false;
    setOutside(null);
    void (async () => {
      let next: Outside;
      try {
        const res = await authFetch(token, clusterEdgesUrl(window.location));
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const all = (await res.json()) as ClusterLink[];
        const id = members.clusterId;
        next = [
          ...all.filter((l) => l.source_cluster === id).map((l) => `to cluster ${l.target_cluster}: ${l.count}`),
          ...all.filter((l) => l.target_cluster === id).map((l) => `from cluster ${l.source_cluster}: ${l.count}`),
        ];
      } catch (e: unknown) {
        next = { problem: e instanceof Error ? e.message : String(e) };
      }
      if (!dropped) setOutside(next);
    })();
    return () => {
      dropped = true;
    };
    // A new object is a new request (or its answer): read the links again for each.
  }, [token, members]);
  return outside;
}

const CELL: React.CSSProperties = { padding: "3px 12px", borderBottom: "1px solid", textAlign: "left" };

function Rows({ caption, head, rows }: { caption: string; head: string[]; rows: string[][] }): React.ReactElement {
  return (
    <table style={{ borderCollapse: "collapse", width: "100%", marginTop: 8 }}>
      <caption style={{ textAlign: "left", fontWeight: 700, padding: "3px 12px" }}>{caption}</caption>
      <thead>
        <tr>
          {head.map((h) => (
            <th key={h} style={CELL}>{h}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row, i) => (
          <tr key={i}>
            {row.map((value, j) => (
              <td key={j} style={CELL}>{value}</td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const BUTTON: React.CSSProperties = { marginRight: 8, fontFamily: "monospace", fontSize: 12 };

interface Props {
  token: string;
  members: Members;
  /** Counts the presses of a row's list button: each moves focus to the heading. */
  focusRequest: number;
  onList: (clusterId: number) => void;
  onClose: () => void;
}

export function ClusterMembers({ token, members, focusRequest, onList, onClose }: Props): React.ReactElement {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (focusRequest > 0) heading.current?.focus();
  }, [focusRequest]);
  const outside = useLinksOutside(token, members);
  const title = `Agents and links of cluster ${members.clusterId}`;
  const cut = (shown: number, all: number, noun: string): React.ReactNode =>
    all > shown && <p>{`Showing the first ${shown} of ${all} ${noun}.`}</p>;

  return (
    <section aria-label={title} style={{ padding: "0 12px 12px", overflowWrap: "anywhere" }}>
      <h2 ref={heading} tabIndex={-1} style={{ fontSize: 12, margin: "0 0 6px" }}>{title}</h2>
      <p role="status" style={{ margin: "0 0 6px" }}>{sentence(members)}</p>
      <button type="button" style={BUTTON} onClick={() => onList(members.clusterId)}>List again</button>
      <button type="button" style={BUTTON} onClick={onClose}>Close the list</button>
      {members.status === "ready" && (
        <>
          <p>States are as they were when the list was read.</p>
          {cut(members.agents.length, members.agentCount, "agents")}
          <Rows caption="Agents" head={["agent", "type", "state"]} rows={members.agents} />
          {cut(members.links.length, members.linkCount, "links")}
          <Rows caption="Links inside the cluster" head={["from", "to", "type"]} rows={members.links} />
          <h3 style={{ fontSize: 12, margin: "8px 0 4px" }}>Links to other clusters</h3>
          {outside === null && <p>Reading the links to other clusters…</p>}
          {outside !== null && !Array.isArray(outside) && (
            <p>The links to other clusters could not be read ({outside.problem}).</p>
          )}
          {Array.isArray(outside) && outside.length === 0 && <p>None.</p>}
          {Array.isArray(outside) && outside.length > 0 && (
            <>
              {cut(Math.min(outside.length, MAX_LISTED_MEMBERS), outside.length, "linked clusters")}
              <ul>
                {outside.slice(0, MAX_LISTED_MEMBERS).map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            </>
          )}
        </>
      )}
    </section>
  );
}
