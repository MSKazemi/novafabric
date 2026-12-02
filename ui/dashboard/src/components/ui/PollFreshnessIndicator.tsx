/**
 * Says, in words, how current a POLLED panel is: "live", "paused — showing
 * data from 14:05", "update failed — showing data from 14:05", "offline — …",
 * "not updated since 14:05", plus "last updated 2 min ago".
 *
 * Same markup and screen-reader behaviour as `FreshnessIndicator` (the state
 * word in a polite live region, the ageing detail outside it, so the ticking
 * age is never re-announced). It owns the clock tick, so ageing re-renders
 * only the indicator, not the panel.
 */
import { useEffect, useState } from 'react';
import { FRESHNESS_TICK_MS } from '../../lib/freshness';
import { describePollFreshness, pollPhase, type PollTracker } from '../../lib/pollFreshness';
import { FreshnessBadge } from './FreshnessIndicator';

export interface PollFreshnessIndicatorProps {
  tracker: PollTracker;
  /** The poll interval in effect (ms): decides when data counts as stale. */
  intervalMs: number;
  /** What the words describe, for the accessible name (e.g. "Alerts"). */
  subject?: string;
  /** Re-render interval for the ageing text (ms). */
  tickMs?: number;
  /** Clock formatter for "showing data from HH:MM" (tests inject a fixed one). */
  clock?: (ms: number) => string;
}

export default function PollFreshnessIndicator({
  tracker,
  intervalMs,
  subject = 'Data',
  tickMs = FRESHNESS_TICK_MS,
  clock,
}: PollFreshnessIndicatorProps) {
  const [, setTick] = useState(0);
  useEffect(() => {
    if (tickMs <= 0) return;
    const id = setInterval(() => setTick((t) => t + 1), tickMs);
    return () => clearInterval(id);
  }, [tickMs]);

  const now = Date.now();
  const phase = pollPhase(tracker, now, intervalMs);
  const f = describePollFreshness(phase, tracker.lastSuccessAt, now, intervalMs, clock);
  return <FreshnessBadge text={f} phase={phase} subject={subject} />;
}
