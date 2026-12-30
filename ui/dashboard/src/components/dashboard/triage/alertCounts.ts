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
 * A line of a log the server could not parse (`unreadable_lines`) may have been
 * an alert, so no count is exact then either.
 *
 * Critical and delivery-failure counts are taken over the rows shown; when the
 * feed holds more than it shows (or the total is a lower bound) they are lower
 * bounds too. A truncated count is never presented as the total.
 *
 * With `alerting_configured: false` the server's built-in sources record no
 * alert at all (ADR-0192 D3), so no count is exact and a zero reads "unknown".
 */
import type { AlertRow } from '../../../lib/api';

export interface CountValue {
  n: number;
  exact: boolean;
  /** `"12"` when exact, `"at least 12"` otherwise; `"unknown"` for a zero nothing could have recorded. */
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
  /** The server said no alert endpoint is configured. */
  alertingOff: boolean;
}

/** The fields of an `/api/alerts/recent` answer this module reads (the last two are additive). */
export interface AlertsFeed {
  alerts: AlertRow[];
  total?: unknown;
  truncated?: unknown;
  unreadable_lines?: unknown;
  alerting_configured?: unknown;
}

export const ALERTING_OFF_REASON =
  'no alert endpoint is configured on this server, so its alert sources record nothing';

function count(n: number, exact: boolean, alertingOff: boolean): CountValue {
  if (exact) return { n, exact, text: String(n) };
  return { n, exact, text: alertingOff && n === 0 ? 'unknown' : `at least ${n}` };
}

/** Log lines the server skipped because it could not parse them; 0 when it reports none. */
export function skippedLines(data: { unreadable_lines?: unknown }): number {
  const n = data.unreadable_lines;
  return typeof n === 'number' && Number.isInteger(n) && n > 0 ? n : 0;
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

  const alertingOff = data.alerting_configured === false;
  const reasons: string[] = alertingOff ? [ALERTING_OFF_REASON] : [];
  if (data.truncated === true) {
    reasons.push('the server read only the newest part of its alert logs, so older alerts were not counted');
  } else if (data.truncated !== false) {
    reasons.push('this server does not report whether it read its whole alert logs');
  }
  const skipped = skippedLines(data);
  if (skipped > 0) {
    reasons.push(
      `the server could not read ${skipped === 1 ? '1 line' : `${skipped} lines`} of its alert logs, so an alert may be missing`,
    );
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
    recent: count(n, complete, alertingOff),
    critical: count(critical, complete && shown === n, alertingOff),
    failed: count(failed, complete && shown === n, alertingOff),
    shown,
    reasons,
    alertingOff,
  };
}

/** What the rows on the Alerts tab cover, in words (issue #276, experimental). */
export interface AlertWindow {
  /** Rows the server returned. */
  count: number;
  /** Oldest and newest readable row timestamp, UTC `YYYY-MM-DDTHH:MM:SSZ`; null when none is readable. */
  oldest: string | null;
  newest: string | null;
  /** True only when the server proved it read everything (same proof as the counts). */
  complete: boolean;
  text: string;
}

function utc(ms: number): string {
  return new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z');
}

function alerts(n: number): string {
  return n === 1 ? '1 alert' : `${n} alerts`;
}

/**
 * The time range the returned rows cover, and whether alerts outside it may exist. Derived from
 * the rows and the same completeness proof as {@link alertCounts}; nothing is assumed about the
 * server's ordering, and an empty feed is a confirmed zero only when that proof holds.
 */
export function alertWindow(data: AlertsFeed, limit: number): AlertWindow {
  const rows = data.alerts;
  const { reasons, alertingOff } = alertCounts(data, limit);
  const complete = reasons.length === 0;
  const times = rows.map((r) => Date.parse(r.timestamp)).filter((t) => !Number.isNaN(t));
  const unreadable = rows.length - times.length;
  const oldest = times.length ? utc(Math.min(...times)) : null;
  const newest = times.length ? utc(Math.max(...times)) : null;

  const parts: string[] = [];
  if (rows.length === 0) {
    parts.push(
      complete
        ? 'No alerts: the server read all of its alert logs and found none.'
        : alertingOff
          ? 'No alerts were returned, but no alert endpoint is configured, so none may have been recorded: this is not a confirmed zero.'
          : 'No alerts were returned, but the server did not prove it read all of its alert logs, so this is not a confirmed zero.',
    );
  } else if (oldest === null) {
    parts.push(`No timestamp could be read on the ${alerts(rows.length)} returned, so no time range is shown.`);
  } else {
    parts.push(
      complete
        ? `Shows all ${alerts(rows.length)} the server holds, from ${oldest} to ${newest} (UTC).`
        : `Shows the ${alerts(rows.length)} returned, from ${oldest} to ${newest} (UTC). Alerts outside this range may exist and are not listed.`,
    );
    if (unreadable > 0) {
      parts.push(
        `${alerts(unreadable)} ${unreadable === 1 ? 'has' : 'have'} a timestamp that could not be read and ${unreadable === 1 ? 'is' : 'are'} outside this range.`,
      );
    }
  }
  return { count: rows.length, oldest, newest, complete, text: parts.join(' ') };
}
