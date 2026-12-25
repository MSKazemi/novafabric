/**
 * The run aggregates and "Failed runs first": beside the list while no run is open (from
 * 1024 px), else in the list column behind a button, so the list keeps its room. There is one
 * instance, moved between the two places rather than mounted again: a move reads nothing and
 * keeps the chosen measure.
 */
import { useCallback, useId, useState, useSyncExternalStore, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { oneStepAtATime } from './useRunFocus';

/** Follows the width `oneStepAtATime` reads. */
function onWidthChange(changed: () => void): () => void {
  if (typeof window.matchMedia !== 'function') return () => {};
  const query = window.matchMedia('(max-width: 1023px)');
  query.addEventListener?.('change', changed);
  return () => query.removeEventListener?.('change', changed);
}

export function useRunsOverview(runOpen: boolean, content: ReactNode): {
  /** Render once, anywhere in the view. */
  portal: ReactNode;
  /** The place beside the list; null while the overview is in the column. */
  beside: ReactNode;
  /** The button and the place in the list column; null while the overview is beside the list. */
  column: ReactNode;
} {
  const narrow = useSyncExternalStore(onWidthChange, oneStepAtATime);
  const [host] = useState(() => document.createElement('div'));
  const place = useCallback((slot: HTMLElement | null) => { slot?.appendChild(host); }, [host]);
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const beside = !narrow && !runOpen;
  return {
    portal: createPortal(content, host),
    beside: beside
      ? (
        <div
          ref={place}
          className="max-w-3xl overflow-hidden rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] [&>div>:last-child]:border-b-0"
        />
      )
      : null,
    column: beside
      ? null
      : (
        <div className="shrink-0 border-b border-[var(--color-border)]">
          <button
            type="button"
            aria-expanded={open}
            aria-controls={panelId}
            onClick={() => setOpen(o => !o)}
            className="flex min-h-6 w-full items-center gap-1.5 px-3 py-1 text-left text-[11px] text-[var(--color-text-muted)] hover:text-[var(--color-text)]"
          >
            <span aria-hidden="true" className="font-mono">{open ? '▾' : '▸'}</span>
            Failed runs and aggregates
          </button>
          <div id={panelId} hidden={!open} className="border-t border-[var(--color-border)] [&>div>div>:last-child]:border-b-0">
            <div ref={place} />
          </div>
        </div>
      ),
  };
}
