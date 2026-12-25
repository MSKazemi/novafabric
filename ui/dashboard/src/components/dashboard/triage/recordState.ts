/**
 * What may be said about an alert or incident, from the fields the API returns.
 *
 * - `GET /api/incidents` returns a lifecycle `status`: `open` and `reported` records are active,
 *   `closed` is the end state. Closed is not "resolved": a wrongly opened incident is closed too.
 * - `GET /api/alerts/recent` returns no lifecycle field: it records that an alert was raised and how
 *   its delivery went. Whether the condition is active or resolved is unknown.
 * - `stale` and `incomplete` are about the read, not the record: rows kept from an earlier read,
 *   and a list the server did not prove it returned in full.
 */
import type { IncidentView } from '../../../lib/api';

export type RecordState = 'active' | 'closed' | 'unknown' | 'stale';
export type DataState = 'stale' | 'incomplete';

/** A status this build does not know is `unknown`, never active. */
export function incidentState(status: string | null | undefined): RecordState {
  if (status === 'open' || status === 'reported') return 'active';
  return status === 'closed' ? 'closed' : 'unknown';
}

export type Filing = 'filed' | 'not-marked' | 'unknown';

/** Whether the record says a report was filed. A closed record may never have been reported. */
export function filingState(inc: Pick<IncidentView, 'status' | 'history'>): Filing {
  if (inc.status === 'reported') return 'filed';
  // No history, or an empty one, says nothing about whether a report was filed.
  if (inc.status !== 'closed' || !inc.history?.length) return 'unknown';
  return inc.history.some((h) => h.kind === 'status' && h.to_value === 'reported') ? 'filed' : 'not-marked';
}
