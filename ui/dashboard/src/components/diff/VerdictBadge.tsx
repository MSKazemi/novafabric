import { clsx } from 'clsx';

import { verdictLabel, type Verdict } from './alignedComparison';

const VERDICT_MARK: Record<Verdict, string> = { changed: '~', added: '+', removed: '−', unchanged: '=', not_compared: '?' };

const VERDICT_TONE: Record<Verdict, string> = {
  changed: 'border-[color-mix(in_oklab,var(--color-status-pending)_40%,transparent)] text-[var(--color-status-pending)]',
  added: 'border-[color-mix(in_oklab,var(--color-status-success)_40%,transparent)] text-[var(--color-status-success)]',
  removed: 'border-[color-mix(in_oklab,var(--color-status-failure)_40%,transparent)] text-[var(--color-status-failure)]',
  unchanged: 'border-[var(--color-border)] text-[var(--color-text-faint)]',
  not_compared: 'border-dashed border-[var(--color-status-pending)] text-[var(--color-status-pending)]',
};

/** A pair's verdict in a word, with a mark, so it does not rest on colour. */
export function VerdictBadge({ verdict, label }: { verdict: Verdict; label?: string }) {
  return (
    <span className={clsx('inline-flex items-center gap-1 rounded border px-1.5 py-px text-[10px] font-medium whitespace-nowrap', VERDICT_TONE[verdict])}>
      <span aria-hidden="true">{VERDICT_MARK[verdict]}</span>
      {label ?? verdictLabel(verdict)}
    </span>
  );
}
