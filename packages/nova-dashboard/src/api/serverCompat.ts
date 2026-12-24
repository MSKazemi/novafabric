/**
 * Does the server speak what this viewer was built for?
 *
 * One read of `GET /api/version` per page load. A page held across an upgrade, or served
 * against another release, otherwise shows only failed requests or a stream that keeps
 * reconnecting. The notice explains; it blocks nothing.
 *
 * Only a readable answer counts. A server without the route (404), a refused or failed
 * read, a malformed body and an absent or unknown `identity` block all say nothing:
 * none of them shows a difference.
 */

import { authFetch } from "../auth/serveToken.js";

/**
 * MAJOR of the dashboard API contract this viewer was written against (the server's
 * `API_CONTRACT_VERSION`). A MINOR difference only adds routes and fields.
 */
export const BUILT_API_MAJOR = 1;

/** The stream subprotocol the viewer offers. */
export const TDP_SUBPROTOCOL = "nova-tdp-v1";

/** The ADS schema ids the viewer decodes. */
export const DECODED_ADS_SCHEMA_IDS: readonly string[] = [
  "ads.v1.cluster_layer",
  "ads.v1.delta_event",
  "ads.v1.subgraph_page.nodes",
  "ads.v1.subgraph_page.edges",
];

const REMEDY =
  "Reload the page. If this stays, open the viewer from the same nova serve that sends the data.";

const strings = (v: unknown): string[] | null =>
  Array.isArray(v) && v.every((x) => typeof x === "string") ? (v as string[]) : null;

const record = (v: unknown): Record<string, unknown> | null =>
  typeof v === "object" && v !== null && !Array.isArray(v) ? (v as Record<string, unknown>) : null;

/** The words to show for one `/api/version` body, or `null` when nothing differs. */
export function compatibilityNotice(body: unknown): string | null {
  const info = record(body);
  if (!info) return null;
  const differs: string[] = [];

  const contract = typeof info.api_contract === "string" ? info.api_contract : "";
  const major = /^(\d+)\.\d+$/.exec(contract)?.[1];
  if (major !== undefined && Number(major) !== BUILT_API_MAJOR) {
    differs.push(`it speaks API contract ${contract}, this viewer was built for ${BUILT_API_MAJOR}.x`);
  }

  const identity = record(info.identity);
  const protocols = identity?.format_version === 1 ? record(identity.topology_protocols) : null;
  const tdp = strings(protocols?.tdp);
  if (tdp && !tdp.includes(TDP_SUBPROTOCOL)) {
    differs.push(`it does not offer the ${TDP_SUBPROTOCOL} stream protocol`);
  }
  const ids = strings(protocols?.ads_schema_ids);
  const missing = ids ? DECODED_ADS_SCHEMA_IDS.filter((id) => !ids.includes(id)) : [];
  if (missing.length > 0) {
    differs.push(`it does not send the data formats ${missing.join(", ")}`);
  }

  if (differs.length === 0) return null;
  return (
    `This topology viewer does not match the server: ${differs.join("; ")}. ` +
    `The graph and counts may be incomplete or stop updating. ${REMEDY}`
  );
}

/** Read `/api/version` and word the difference; `null` whenever nothing can be said. */
export async function readCompatibilityNotice(
  token: string,
  origin: string,
  signal: AbortSignal,
): Promise<string | null> {
  try {
    const res = await authFetch(token, `${origin}/api/version`, { signal });
    return res.ok ? compatibilityNotice(await res.json()) : null;
  } catch {
    // Offline, aborted or not JSON: the requests that matter report their own errors.
    return null;
  }
}
