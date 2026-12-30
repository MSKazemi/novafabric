/**
 * Says how many of the runs behind a summed answer may hold fewer call records
 * than were made. Renders nothing when the response carries neither count.
 */
export interface CaptureGapCounts {
  runs_with_capture_gaps?: number;
  capture_gaps_unchecked_runs?: number;
}

export default function CaptureGapNotice({ source }: { source: CaptureGapCounts | null | undefined }) {
  const gapped = source?.runs_with_capture_gaps ?? 0;
  const unchecked = source?.capture_gaps_unchecked_runs ?? 0;
  if (!gapped && !unchecked) return null;
  return (
    <div role="status" className="text-xs text-[var(--color-text-muted)] border border-[var(--color-border-strong)] rounded px-3 py-2">
      {gapped > 0 && (
        <p>
          {gapped} {gapped === 1 ? 'run' : 'runs'} could not record every model or tool call, so call
          totals may be low.
        </p>
      )}
      {unchecked > 0 && (
        <p>
          {unchecked} {unchecked === 1 ? 'run was' : 'runs were'} not checked for calls that could not
          be recorded.
        </p>
      )}
    </div>
  );
}
