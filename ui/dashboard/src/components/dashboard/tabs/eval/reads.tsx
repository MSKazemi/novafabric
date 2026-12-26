/** What the parts of the Eval screen share: running a read operation, and saying that one failed. */
import { useCallback, useEffect, useRef, useState } from 'react';
import { Skeleton } from '../../../ui/Skeleton';
import ConsoleReadError, { type FailedRead } from '../../commands/ConsoleReadError';
import { runConsoleRead } from '../../commands/consoleRead';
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

/** A read that was refused or failed, shown as that and never as an empty answer. */
export function ReadFailed({ outcome, what, onRetry }: { outcome: FailedRead; what: string; onRetry?: () => void }) {
  return <ConsoleReadError outcome={outcome} what={what} onRetry={onRetry} />;
}

export const PANEL = 'space-y-3 border-t border-[var(--color-border)] pt-4';
export const HEADING = 'text-sm font-semibold text-[var(--color-text)]';
export const INPUT = 'px-2 py-1 text-xs font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]';
export const LABEL = 'flex flex-col gap-1 text-2xs text-[var(--color-text-muted)]';
export const MUTED = 'text-xs text-[var(--color-text-muted)] leading-relaxed';

/** A read under way: the words for it, over the shared placeholder. */
export function Reading({ children }: { children: string }) {
  return (
    <div className="space-y-2">
      <p role="status" className={MUTED}>{children}</p>
      <Skeleton height="h-8" />
    </div>
  );
}
