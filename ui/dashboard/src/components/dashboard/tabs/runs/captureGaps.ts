/**
 * `capture_gaps` of a run: what the capture says it could not record. A count of
 * 0 is then not "no call was made", and a higher count may be low.
 */
export type CaptureGaps = Record<string, string>;

/** The gaps that concern model and tool call records; output gaps do not. */
const CALL_GAPS = ['wire_capture', 'in_pod_capsule_sync'];

/** `key: word` for the call gaps, or null where no call record is known to be missing. */
export function callGapReason(gaps: CaptureGaps | undefined): string | null {
  const named = CALL_GAPS.filter((key) => gaps?.[key]).map((key) => `${key}: ${gaps![key]}`);
  return named.length > 0 ? `The capture could not record every call (${named.join(', ')}).` : null;
}

/** One count of a run summary, as the facts list shows it. */
export function callCountText(count: number, gaps: CaptureGaps | undefined): string | number {
  if (callGapReason(gaps) === null) return count;
  return count === 0 ? 'not captured' : `${count} (may be partial)`;
}

/** The "3m · 1t" of a run list row. */
export function runCallsText(models: number, tools: number, gaps: CaptureGaps | undefined): string {
  if (callGapReason(gaps) === null) return `${models}m · ${tools}t`;
  return models === 0 && tools === 0 ? 'calls not captured' : `${models}m · ${tools}t, may be partial`;
}
