import { agoText } from './freshness';

/**
 * Said instead of "Detected" unless the server says the report is current
 * (`stale === false`); `null` when it is.
 */
export function collectorFreshnessText(
  stale: boolean | null | undefined,
  ageSeconds: number | null | undefined,
  now = Date.now(),
): string | null {
  if (stale === false) return null;
  if (stale === true && ageSeconds != null) {
    return `Stale — last update ${agoText(now - ageSeconds * 1000, now)}. The collector may have stopped; these values are from that update.`;
  }
  return 'Unknown — the age of this report cannot be told. The collector may have stopped; these values may be old.';
}
