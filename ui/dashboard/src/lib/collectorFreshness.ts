import { agoText } from './freshness';

/** Said instead of "Detected" when the collector's last report is old. */
export function staleCollectorText(ageSeconds: number | null | undefined, now = Date.now()): string {
  const when = ageSeconds == null ? 'at an unknown time' : agoText(now - ageSeconds * 1000, now);
  return `Stale — last update ${when}. The collector may have stopped; these values are from that update.`;
}
