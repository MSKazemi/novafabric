/**
 * Endpoint URLs the topology viewer calls.
 *
 * HTTP endpoints carry no token: {@link authFetch} sends it as an `Authorization`
 * header. The two transports that cannot set a header keep `?token=`:
 *
 *   - the TDP WebSocket `/topology/stream` (browsers cannot set headers on a
 *     WebSocket handshake; the server reads the query token only), and
 *   - the metrics `EventSource` `/metrics/stream` (`EventSource` has no header API).
 *
 * The TV-5 WebSocket `/api/tv5/ws` is the third one; its builder is `tv5WsUrl` in
 * `components/topology/TV5Panel.tsx`.
 *
 * @see ../auth/serveToken.ts
 */

export interface PageLocation {
  protocol: string;
  host: string;
  origin: string;
}

export function clustersUrl(loc: PageLocation): string {
  return `${loc.origin}/topology/clusters`;
}

export function clusterEdgesUrl(loc: PageLocation): string {
  return `${loc.origin}/topology/cluster-edges`;
}

export function clusterListUrl(loc: PageLocation): string {
  return `${loc.origin}/topology/cluster-list`;
}

/** Header-less transport: keeps the token in the query. */
export function topologyStreamWsUrl(token: string, loc: PageLocation): string {
  const proto = loc.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${loc.host}/topology/stream?token=${encodeURIComponent(token)}`;
}

/** Header-less transport (`EventSource`): keeps the token in the query. */
export function metricsSseUrl(token: string, loc: PageLocation): string {
  return `${loc.origin}/metrics/stream?token=${encodeURIComponent(token)}`;
}
