import { clsx } from 'clsx';
import type { RunSummary } from '../../lib/api';
import { runLabel, startedText } from '../../lib/runUtils';
import { shortIdBothEnds } from '../../lib/shortId';

/**
 * A run in a list to choose from: its name, and under it the short id and the start time.
 * Runs of one script have the same name. The full id is in the text a screen reader gets
 * and in the tooltip. The parent must be positioned: `sr-only` text is placed against it.
 */
export default function RunName({ run, quiet = 'text-[var(--color-text-faint)]' }: { run: RunSummary; quiet?: string }) {
  const short = shortIdBothEnds(run.run_id);
  return (
    <span className="flex-1 min-w-0 font-mono" title={run.run_id}>
      <span className="block truncate text-[var(--color-text)]">{runLabel(run)}</span>
      <span className={clsx('block text-[10px]', quiet)}>
        {short} · {startedText(run.created_at)}
        {short !== run.run_id && <span className="sr-only">, run id {run.run_id}</span>}
      </span>
    </span>
  );
}
