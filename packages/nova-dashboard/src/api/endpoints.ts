/**
 * Endpoint URLs the topology viewer calls.
 *
 * HTTP endpoints carry no token: {@link authFetch} sends it as an `Authorization`
 * header. The three transports that cannot set a header keep `?token=`:
 *
 *   - the TDP WebSocket `/topology/stream` (browsers cannot set headers on a
 *     WebSocket handshake; the server reads the query token only),
 *   - the metrics `EventSource` `/metrics/stream` (`EventSource` has no header API), and
 *   - the TV-5 WebSocket `/api/tv5/ws` (same reason; the server closes the socket
 *     with 4401 without the token — review go-collector-ts-packages-08).
 *
 * This is the only module that may put the token into a URL; a source guard in
 * `test/auth/serve-token.test.ts` enforces that.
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

/** Header-less transport (TV-5 WebSocket): keeps the token in the query. */
export function tv5WsUrl(token: string, loc: { protocol: string; host: string }): string {
  const protocol = loc.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${loc.host}/api/tv5/ws?token=${encodeURIComponent(token)}`;
}
