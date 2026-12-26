/** What the parts of the Eval screen share: running a read operation, and saying that one failed. */
import { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from '../../../ui/primitives';
import StatusMark from '../../../ui/primitives/StatusMark';
import { FAILURE_TEXT, runConsoleRead, type ReadOutcome } from '../../commands/consoleRead';
import type { ResultState } from '../../commands/ResultView';

/** One read at a time: a newer one drops the older one's answer. */
export function useRead() {
  const [outcome, setOutcome] = useState<ResultState>(null);
  const request = useRef<AbortController | null>(null);

  const stop = useCallback(() => {
    request.current?.abort();
    request.current = null;
  }, []);
  useEffect(() => stop, [stop]);

  const run = useCallback((slug: string, params: Record<string, unknown>) => {
    stop();
    const controller = new AbortController();
    request.current = controller;
    setOutcome({ state: 'loading' });
    void runConsoleRead(slug, params, controller.signal).then((next) => {
      if (request.current === controller) setOutcome(next);
    });
  }, [stop]);

  const reset = useCallback(() => {
    stop();
    setOutcome(null);
  }, [stop]);

  const cancel = useCallback(() => {
    stop();
    setOutcome({ state: 'cancelled' });
  }, [stop]);

  return { outcome, run, reset, cancel };
}

type Failed = Exclude<ReadOutcome, { state: 'done' } | { state: 'cancelled' }>;

/** A read that was refused or failed, shown as that and never as an empty answer. */
export function ReadFailed({ outcome, onRetry }: { outcome: Failed; onRetry?: () => void }) {
  const text = FAILURE_TEXT[outcome.state];
  return (
    <div role="alert" className="space-y-1 rounded border border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] p-3 text-xs">
      <p className="flex items-center gap-2 font-medium text-[var(--color-text)]">
        <StatusMark tone="failure" size={12} />
        {text.title}
      </p>
      {outcome.message && <p className="font-mono text-[var(--color-text-muted)] break-words">{outcome.message}</p>}
      <p className="text-[var(--color-text)]">{text.next}</p>
      {onRetry && <Button size="sm" onClick={onRetry}>Try again</Button>}
    </div>
  );
}

export const PANEL = 'space-y-3 border-t border-[var(--color-border)] pt-4';
export const HEADING = 'text-sm font-semibold text-[var(--color-text)]';
export const INPUT = 'px-2 py-1 text-xs font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]';
export const LABEL = 'flex flex-col gap-1 text-2xs text-[var(--color-text-muted)]';
export const MUTED = 'text-xs text-[var(--color-text-muted)] leading-relaxed';
