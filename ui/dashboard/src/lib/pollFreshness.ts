/**
 * Freshness of POLLED data, in words — the polling twin of `freshness.ts`
 * (which covers the pushed `/api/runs/stream` list).
 *
 * A polled panel is only current while its last refresh succeeded recently.
 * When a refresh fails, the browser goes offline, the user pauses
 * auto-refresh, or the tab was in the background (polling pauses there), the
 * panel keeps showing the last good data — and this module makes it say so:
 *
 *   live · loading… · refreshing… · paused — showing data from HH:MM ·
 *   update failed — showing data from HH:MM · offline — showing data from HH:MM ·
 *   not updated since HH:MM · access refused — nothing shown
 *
 * The one exception to "keep the last good data" is a refusal (HTTP 403): the
 * token may no longer read this panel, so what it showed is dropped, not kept.
 *
 * It also computes the next poll delay: the normal interval while healthy,
 * capped jittered exponential backoff after consecutive failures, so a dead
 * server is not polled at full rate. Pure functions, no React:
 * tests/unit/poll-freshness.test.tsx.
 */
import { agoText, clockText, type FreshnessText } from './freshness';

/** Hard cap on the delay between polls after repeated failures (ms). */
export const POLL_BACKOFF_MAX_MS = 5 * 60_000;

/**
 * Data whose last successful refresh is older than this many intervals (plus
 * `STALE_GRACE_MS`) is "not updated since …", even with no failure recorded —
 * e.g. right after the tab returns from the background.
 */
export const STALE_AFTER_INTERVALS = 2;
export const STALE_GRACE_MS = 5_000;

export interface PollTracker {
  /** Epoch ms of the last successful refresh; null = nothing loaded yet. */
  lastSuccessAt: number | null;
  /** Consecutive failed refreshes (0 while healthy). */
  failures: number;
  /** A refresh is in flight. */
  inFlight: boolean;
  /** Auto-refresh is switched off by the user. */
  paused: boolean;
  /** The browser reports no network (`navigator.onLine === false`). */
  browserOffline: boolean;
  /**
   * The last refresh was refused (HTTP 403): the data held before was dropped.
   * Cleared by the next attempt that ends any other way (success or another
   * kind of failure), so a later network error is not reported as a refusal.
   */
  refused: boolean;
}

export type PollEvent =
  | { type: 'poll-started' }
  | { type: 'poll-ok'; at: number }
  | { type: 'poll-failed'; at: number }
  | { type: 'poll-refused'; at: number }
  | { type: 'paused' }
  | { type: 'resumed' }
  | { type: 'browser-offline' }
  | { type: 'browser-online' };

export type PollPhase =
  | 'connecting'
  | 'live'
  | 'refreshing'
  | 'paused'
  | 'retrying'
  | 'offline'
  | 'stale'
  | 'refused';

export const INITIAL_POLL_TRACKER: PollTracker = {
  lastSuccessAt: null,
  failures: 0,
  inFlight: false,
  paused: false,
  browserOffline: false,
  refused: false,
};

export function reducePoll(s: PollTracker, e: PollEvent): PollTracker {
  switch (e.type) {
    case 'poll-started':
      return s.inFlight ? s : { ...s, inFlight: true };
    case 'poll-ok':
      return { ...s, inFlight: false, failures: 0, lastSuccessAt: e.at, refused: false };
    case 'poll-failed':
      // Not a refusal: back to the ordinary retrying phase. Data dropped by an
      // earlier refusal stays dropped (lastSuccessAt stays null).
      return { ...s, inFlight: false, failures: s.failures + 1, refused: false };
    case 'poll-refused':
      // Nothing is shown any more, so there is no "data from HH:MM" to label.
      return { ...s, inFlight: false, failures: s.failures + 1, lastSuccessAt: null, refused: true };
    case 'paused':
      return s.paused ? s : { ...s, paused: true };
    case 'resumed':
      return s.paused ? { ...s, paused: false } : s;
    case 'browser-offline':
      return s.browserOffline ? s : { ...s, browserOffline: true };
    case 'browser-online':
      return s.browserOffline ? { ...s, browserOffline: false } : s;
    default:
      return s;
  }
}

/** Age (ms) past which a successful refresh no longer counts as current. */
export function staleAfterMs(intervalMs: number): number {
  return Math.max(0, intervalMs) * STALE_AFTER_INTERVALS + STALE_GRACE_MS;
}

export function pollPhase(s: PollTracker, now: number, intervalMs: number): PollPhase {
  if (s.browserOffline) return 'offline';
  if (s.refused) return 'refused';
  if (s.paused) return s.lastSuccessAt === null && s.inFlight ? 'connecting' : 'paused';
  if (s.failures > 0) return 'retrying';
  if (s.lastSuccessAt === null) return 'connecting';
  if (now - s.lastSuccessAt > staleAfterMs(intervalMs)) {
    return s.inFlight ? 'refreshing' : 'stale';
  }
  return 'live';
}

/**
 * Delay before the next poll. Healthy (`failures` = 0): exactly `intervalMs`.
 * After n consecutive failures: `intervalMs · 2^n`, capped at `maxMs`, with
 * equal jitter (drawn from [d/2, d]) so many tabs do not retry in lockstep —
 * but never shorter than `intervalMs`, so a failing server is never polled
 * faster than a healthy one. `random` is injectable for tests.
 */
export function nextPollDelay(
  failures: number,
  intervalMs: number,
  random: () => number = Math.random,
  maxMs: number = POLL_BACKOFF_MAX_MS,
): number {
  const base = Math.max(1, intervalMs);
  // NaN counts as healthy; anything huge (incl. Infinity) simply hits the cap.
  const n = Number.isNaN(failures) ? 0 : Math.max(0, Math.floor(Math.min(failures, 1000)));
  if (n === 0) return base;
  const cap = Math.max(base, maxMs);
  // 2^n overflows to Infinity for large n; Math.min caps it.
  const d = Math.min(base * Math.pow(2, n), cap);
  const r = Math.min(1, Math.max(0, Number(random()) || 0));
  return Math.max(base, Math.round(d / 2 + r * (d / 2)));
}

/** "every 15 s", "every 2 min". */
function everyText(intervalMs: number): string {
  const s = Math.max(1, Math.round(intervalMs / 1000));
  return s < 60 ? `every ${s} s` : `every ${Math.round(s / 60)} min`;
}

export function describePollFreshness(
  phase: PollPhase,
  lastSuccessAt: number | null,
  now: number,
  intervalMs: number,
  clock: (ms: number) => string = clockText,
): FreshnessText {
  const updated = lastSuccessAt !== null ? `last updated ${agoText(lastSuccessAt, now)}` : null;
  const from =
    lastSuccessAt !== null ? `showing data from ${clock(lastSuccessAt)}` : 'no data loaded yet';
  switch (phase) {
    case 'live':
      return {
        label: 'live',
        detail: updated,
        tone: 'ok',
        title: `Refreshing ${everyText(intervalMs)}. The last refresh succeeded.`,
      };
    case 'refreshing':
      return {
        label: 'refreshing…',
        detail: updated,
        tone: 'pending',
        title: 'The data is older than the refresh interval (the tab was in the background); a refresh is in flight.',
      };
    case 'paused':
      return {
        label: `paused — ${from}`,
        detail: updated,
        tone: 'pending',
        title: 'Auto-refresh is paused. The data is as of the last refresh and is not updating.',
      };
    case 'retrying':
      return {
        label: `update failed — ${from}`,
        detail: updated,
        tone: 'bad',
        title: 'The last refresh failed. Retrying with growing delays; the data shown is not current.',
      };
    case 'offline':
      return {
        label: `offline — ${from}`,
        detail: updated,
        tone: 'bad',
        title: 'The browser reports no network. Refreshing resumes when it is back; the data shown is not current.',
      };
    case 'stale':
      return {
        label: lastSuccessAt !== null ? `not updated since ${clock(lastSuccessAt)}` : 'no data loaded yet',
        detail: updated,
        tone: 'bad',
        title: 'No refresh has succeeded for longer than the refresh interval; the data shown is not current.',
      };
    case 'refused':
      return {
        label: 'access refused — nothing shown',
        detail: null,
        tone: 'bad',
        title:
          'The server refused this request (HTTP 403): the token in use may not read this panel. The data shown before was cleared; retries continue with growing delays.',
      };
    case 'connecting':
    default:
      return {
        label: 'loading…',
        detail: null,
        tone: 'pending',
        title: 'Loading for the first time.',
      };
  }
}
