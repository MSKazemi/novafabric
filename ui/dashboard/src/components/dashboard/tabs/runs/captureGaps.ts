/**
 * `capture_gaps` of a run: what the capture says it could not record. A count of
 * 0 is then not "no call was made", and a higher count may be low.
 */
export type CaptureGaps = Record<string, string>;

/** The gaps that concern model and tool call records; output gaps do not. */
const CALL_GAPS = ['wire_capture', 'in_pod_capsule_sync', 'capture_health'];
/** `manifest` says it was not read: whether calls are missing is not known. */
const notChecked = (gaps: CaptureGaps | undefined) => Boolean(gaps?.manifest);

/** `key: word` for the call gaps, or null where no call record is known to be missing. */
export function callGapReason(gaps: CaptureGaps | undefined): string | null {
  if (notChecked(gaps)) {
    return "The capsule's manifest could not be checked, so it is not known whether every call was recorded.";
  }
  const named = CALL_GAPS.filter((key) => gaps?.[key]).map((key) => `${key}: ${gaps![key]}`);
  return named.length > 0 ? `The capture could not record every call (${named.join(', ')}).` : null;
}

/** One count of a run summary, as the facts list shows it. */
export function callCountText(count: number, gaps: CaptureGaps | undefined): string | number {
  if (callGapReason(gaps) === null) return count;
  if (notChecked(gaps)) return count === 0 ? 'not checked' : `${count} (not checked)`;
  return count === 0 ? 'not captured' : `${count} (may be partial)`;
}

/** The "3m · 1t" of a run list row. */
export function runCallsText(models: number, tools: number, gaps: CaptureGaps | undefined): string {
  if (callGapReason(gaps) === null) return `${models}m · ${tools}t`;
  const none = models === 0 && tools === 0;
  if (notChecked(gaps)) return none ? 'calls not checked' : `${models}m · ${tools}t, not checked`;
  return none ? 'calls not captured' : `${models}m · ${tools}t, may be partial`;
}
