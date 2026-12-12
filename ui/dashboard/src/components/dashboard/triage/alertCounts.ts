/**
 * Alerts tab summary counts, exact or a lower bound (issue #276, experimental).
 *
 * `GET /api/alerts/recent` is a bounded read: each log is tailed up to a row cap
 * and a byte window, and the response carries `total` (rows the server counted)
 * and `truncated` (a byte window ran out before the row cap). A count is shown
 * as exact only when the contract proves nothing was left unread:
 *
 *  - `truncated` is `false` — an older server that omits the field gives no such
 *    proof, so its counts are lower bounds;
 *  - the server's `total` is below the page `limit` — the server reads at least
 *    `limit` rows per log to fill a page, so a total under it means no log
 *    reached its row cap. At or above it, more alerts may exist.
 *
 * Critical and delivery-failure counts are taken over the rows shown; when the
 * feed holds more than it shows (or the total is a lower bound) they are lower
 * bounds too. A truncated count is never presented as the total.
 */
import type { AlertRow } from '../../../lib/api';

export interface CountValue {
  n: number;
  exact: boolean;
  /** `"12"` when exact, `"at least 12"` otherwise. */
  text: string;
}

export interface AlertCounts {
  /** Alerts the server counted (`total`), or the rows shown when it sent no usable total. */
  recent: CountValue;
  critical: CountValue;
  failed: CountValue;
  /** Rows the counts of `critical` and `failed` were taken over. */
  shown: number;
  /** Why the counts are lower bounds, in words; empty when every count is exact. */
  reasons: string[];
}

/** The fields of an `/api/alerts/recent` answer this module reads (`truncated` is additive). */
export interface AlertsFeed {
  alerts: AlertRow[];
  total?: unknown;
  truncated?: unknown;
}

function count(n: number, exact: boolean): CountValue {
  return { n, exact, text: exact ? String(n) : `at least ${n}` };
}

export function isFailedDelivery(row: AlertRow): boolean {
  return row.outcome === 'failed' || row.outcome === 'dropped';
}

export function alertCounts(data: AlertsFeed, limit: number): AlertCounts {
  const rows = data.alerts;
  const shown = rows.length;
  const total =
    typeof data.total === 'number' && Number.isInteger(data.total) && data.total >= shown ? data.total : null;
  const n = total ?? shown;

  const reasons: string[] = [];
  if (data.truncated === true) {
    reasons.push('the server read only the newest part of its alert logs, so older alerts were not counted');
  } else if (data.truncated !== false) {
    reasons.push('this server does not report whether it read its whole alert logs');
  }
  if (n >= limit) {
    reasons.push(
      total === null
        ? `the feed returns at most ${limit} alerts and did not report how many it found`
        : `the server stops counting at a per-log row cap, and a total of ${n} (not below the ${limit} requested) may have reached it`,
    );
  }
  const complete = reasons.length === 0;
  // Complete means every counted row is on the page (total < limit), so the
  // per-row counts are exact too; otherwise they cover the rows shown only.
  const critical = rows.filter((r) => r.severity === 'critical').length;
  const failed = rows.filter(isFailedDelivery).length;
  return {
    recent: count(n, complete),
    critical: count(critical, complete && shown === n),
    failed: count(failed, complete && shown === n),
    shown,
    reasons,
  };
}
