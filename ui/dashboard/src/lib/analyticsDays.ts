import type { AnalyticsBucket } from './api';

const DAY_MS = 86_400_000;

/**
 * The index names only the days that have runs. A chart needs the days between
 * them too, or it draws them as neighbours and joins a line across them.
 */
export function everyDay(buckets: AnalyticsBucket[]): AnalyticsBucket[] {
  const at = (day: string) => Date.parse(`${day}T00:00:00Z`);
  const first = at(buckets[0]?.bucket ?? '');
  const last = at(buckets[buckets.length - 1]?.bucket ?? '');
  if (!((last - first) / DAY_MS <= 1000)) return buckets;
  const known = new Map(buckets.map((b) => [b.bucket, b]));
  const days: AnalyticsBucket[] = [];
  let found = 0;
  for (let t = first; t <= last; t += DAY_MS) {
    const day = new Date(t).toISOString().slice(0, 10);
    const bucket = known.get(day);
    if (bucket) found += 1;
    days.push(bucket ?? {
      bucket: day, run_count: 0, failed_count: 0, model_call_count: 0, tool_call_count: 0,
      duration_ms_p50: null, duration_ms_p95: null, duration_ms_max: null,
    });
  }
  // A bucket that is not a day is never dropped: show the list as it came.
  return found === buckets.length ? days : buckets;
}
