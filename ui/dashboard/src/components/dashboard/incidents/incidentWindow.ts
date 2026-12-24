/**
 * What the Incidents tab's rows cover, in words (issue #276, experimental).
 *
 * `GET /api/incidents` takes no time range: it returns the newest incidents by the
 * time they occurred, up to a cap, with `total` and `truncated`. The range shown is
 * therefore the one the returned rows span, never a filter that was applied, and
 * "all" is said only when the server reported that nothing was left out.
 */
import type { IncidentView } from '../../../lib/api';

/** The read the tab makes. */
export const INCIDENTS_QUERY = 'GET /api/incidents';

const utc = (ms: number): string => new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z');
const incidents = (n: number): string => (n === 1 ? '1 incident' : `${n} incidents`);

export function incidentWindow(
  rows: readonly Pick<IncidentView, 'occurred_at'>[],
  page: { total?: unknown; truncated?: unknown },
  readAtMs: number,
): string {
  const n = rows.length;
  const total = typeof page.total === 'number' ? page.total : null;
  const complete = page.truncated === false;
  const read = `No time filter; read ${utc(readAtMs)}.`;

  if (n === 0) {
    return complete
      ? `${read} The server holds no incidents.`
      : `${read} No incidents were returned, and this server does not say whether it left any out.`;
  }

  const times = rows.map((r) => Date.parse(r.occurred_at)).filter((t) => !Number.isNaN(t));
  const unreadable = n - times.length;
  const range = times.length === 0
    ? 'no occurrence time could be read, so no time range is shown'
    : `occurred from ${utc(Math.min(...times))} to ${utc(Math.max(...times))} (UTC)`;
  const which = complete
    ? `Shows all ${incidents(n)} the server holds`
    : page.truncated === true
      ? `Shows the newest ${n}${total === null ? '' : ` of ${total}`} by occurrence; older ones are not listed`
      : `Shows the ${incidents(n)} returned; this server does not say whether it left any out`;
  const skipped = times.length > 0 && unreadable > 0
    ? ` ${incidents(unreadable)} had an occurrence time that could not be read.`
    : '';
  return `${read} ${which}: ${range}.${skipped}`;
}
