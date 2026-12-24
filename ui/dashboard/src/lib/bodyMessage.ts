/** The answer for a request the server has no route for: another release, not a missing item. */
export const NO_ROUTE_MESSAGE =
  "the server has no route for this request, so its novafabric release may differ from this dashboard's (press ? to compare them)";

/**
 * What the server framework itself answers when no route matches. The routes of
 * `nova serve` name what they did not find, so these exact words never mean "no such run".
 */
const NO_ROUTE_DETAILS: ReadonlySet<unknown> = new Set(['Not Found', 'Method Not Allowed']);

/**
 * The message of a failed response's JSON body: `detail` (FastAPI), else `note` / `error`
 * (routes that answer a refusal as `{ok:false, error, note}`, e.g. the PII erase legal-hold
 * 409 — the user saw only "409 Conflict", review frontend-dashboard-13).
 */
export function bodyMessage(body: unknown, fallback: string): string {
  if (!body || typeof body !== 'object') return fallback;
  const b = body as Record<string, unknown>;
  if (NO_ROUTE_DETAILS.has(b.detail)) return NO_ROUTE_MESSAGE;
  for (const key of ['detail', 'note', 'error']) {
    const v = b[key];
    if (typeof v === 'string' && v.trim()) return v;
    // FastAPI validation errors carry a structured `detail`; keep it legible, not "[object Object]".
    if (key === 'detail' && v !== null && v !== undefined && typeof v === 'object') return JSON.stringify(v);
  }
  return fallback;
}
