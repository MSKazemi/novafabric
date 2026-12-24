/** What the tables of several runs share: a run's column and its cell. */
import { describeRow, type AlignedComparison, type AlignedRow, type StreamKey } from './alignedComparison';
import { mayBeUnloaded } from './multiAlignment';
import { VerdictBadge } from './VerdictBadge';

export interface MultiRun {
  runId: string;
  /** Baseline → this run, as the server answered; null without an answer. */
  comparison: AlignedComparison | null;
  busy: boolean;
}

export const CELL = 'border-t border-[var(--color-border)] px-2 py-1.5 align-top';
export const HEAD = `${CELL} text-left font-medium`;
export const BUTTON = 'rounded border border-[var(--color-border-strong)] px-2 py-1 text-[11px] font-medium text-[var(--color-text)] hover:bg-[var(--color-bg-sunken)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]';
export const MUTED = 'text-[var(--color-text-muted)]';

/** What a column says while it has no answer: never a verdict. */
export function unanswered(run: MultiRun): string {
  return run.busy ? 'comparing…' : 'no comparison';
}

export function FirstMark() {
  return <span className="ml-1 text-[10px] font-semibold text-[var(--color-status-pending)]">First divergence</span>;
}

export function Cell({ run, row, stream }: { run: MultiRun; row: AlignedRow | null; stream: StreamKey }) {
  if (!run.comparison) return <span className={MUTED}>{unanswered(run)}</span>;
  if (!row) return <span className={MUTED}>{mayBeUnloaded(run.comparison, stream) ? 'Not loaded' : 'Not listed'}</span>;
  return (
    <>
      <VerdictBadge verdict={row.verdict} label={row.verdict === 'removed' ? 'Not in this run' : undefined} />
      {(row.verdict === 'changed' || row.verdict === 'not_compared') && (
        <span className={`ml-1 ${MUTED}`}>{describeRow(row)}</span>
      )}
      {row.isFirstDivergence && <FirstMark />}
    </>
  );
}
