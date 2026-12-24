/**
 * Endpoint URLs the topology viewer calls.
 *
 * No URL carries the serve token. HTTP requests send it as an `Authorization`
 * header ({@link authFetch}). Three transports cannot set a header, so each
 * connection asks for a single-use ticket first ({@link mintStreamTicket}) and
 * puts that in the query:
 *
 *   - the TDP WebSocket `/topology/stream`,
 *   - the metrics `EventSource` `/metrics/stream`, and
 *   - the TV-5 WebSocket `/api/tv5/ws`.
 *
 * A source guard in `test/auth/serve-token.test.ts` fails on a token in a URL.
 *
 * @see ../auth/serveToken.ts
 */

import { authFetch } from "../auth/serveToken.js";

export interface PageLocation {
  protocol: string;
  host: string;
  origin: string;
}

export function clustersUrl(loc: PageLocation): string {
  return `${loc.origin}/topology/clusters`;
}

/** Names what the server's last grouping or layout could not do; absent when all is well. */
export const TOPOLOGY_PROBLEM_HEADER = "X-Nova-Topology-Problem";

export function clusterEdgesUrl(loc: PageLocation): string {
  return `${loc.origin}/topology/cluster-edges`;
}

export function clusterListUrl(loc: PageLocation): string {
  return `${loc.origin}/topology/cluster-list`;
}

export type StreamName = "topology" | "metrics" | "tv5";

/** A single-use ticket for one connection to `stream`; the token goes in a header. */
export async function mintStreamTicket(token: string, stream: StreamName): Promise<string> {
  const res = await authFetch(token, "/api/stream-ticket", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ stream }),
  });
  if (!res.ok) throw new Error(`stream ticket: HTTP ${res.status}`);
  return ((await res.json()) as { ticket: string }).ticket;
}

export function topologyStreamWsUrl(ticket: string, loc: PageLocation): string {
  const proto = loc.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${loc.host}/topology/stream?ticket=${encodeURIComponent(ticket)}`;
}

export function metricsSseUrl(ticket: string, loc: PageLocation): string {
  return `${loc.origin}/metrics/stream?ticket=${encodeURIComponent(ticket)}`;
}

export function tv5WsUrl(ticket: string, loc: { protocol: string; host: string }): string {
  const protocol = loc.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${loc.host}/api/tv5/ws?ticket=${encodeURIComponent(ticket)}`;
}
