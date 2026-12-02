/**
 * Shared selection plumbing for the Trace view's Thread and Swimlane tabs
 * (issue #268, third slice). They follow the same `?event=` selection as the
 * Events view and the Waterfall, through the same {@link TraceSync} the
 * Waterfall takes: a call is matched to its event by record identity
 * (`sync.rows`), never by re-deriving a key.
 *
 * Behaviour, the same as the Waterfall's: a new selection is scrolled into
 * view and said once, politely, in this tab's live region. When the selection
 * arrives with `focusSelected` (Jump to first failure, Show in trace), focus
 * moves to the selected call instead and the focused button speaks it, so
 * nothing is announced twice. A selection this tab does not draw is said, not
 * replaced by another call.
 */
import { useEffect, useRef, useState } from 'react';
import type { TraceRowEvent, TraceSync } from './TraceWaterfall';

export type CallView = 'Thread' | 'Swimlane';

/** DOM id of a selectable call in the Thread or Swimlane tab. */
export function callRowId(view: CallView, key: string): string {
  return `${view.toLowerCase()}-call-${key.replace(/[^A-Za-z0-9_-]/g, '_')}`;
}

/** Spoken outcome, the Events view's words. */
export function outcomeWords(outcome: TraceRowEvent['outcome']): string {
  return outcome === 'ok' ? 'ok' : outcome === 'failed' ? 'failed' : 'outcome unknown';
}

/**
 * Follow the shared selection in one call tab. `drawn` is the selected
 * event's row when this tab draws it; `notDrawn` says why it does not.
 * Returns the text of the tab's polite live region.
 */
export function useCallSelection(
  view: CallView,
  sync: TraceSync | undefined,
  drawn: TraceRowEvent | null,
  notDrawn: string | null,
): string {
  const [announcement, setAnnouncement] = useState('');
  const selectedKey = sync?.selectedKey ?? '';
  const lastHandled = useRef('');
  useEffect(() => {
    if (!selectedKey) { lastHandled.current = ''; return; }
    if (lastHandled.current === selectedKey) return;
    lastHandled.current = selectedKey;
    const el = drawn ? document.getElementById(callRowId(view, selectedKey)) : null;
    if (drawn && el) {
      if (typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      if (sync?.focusSelected) {
        const target = el.matches('button') ? el : el.querySelector<HTMLElement>('button[aria-current="true"]');
        target?.focus();
        sync.onFocused?.();
        // The focused button speaks the selection: no second announcement.
        return;
      }
      setAnnouncement(`${view}: ${drawn.label} selected.`);
    } else if (notDrawn) {
      setAnnouncement(`${view}: the selected event is not drawn. ${notDrawn}`);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedKey, drawn, notDrawn]);
  return announcement;
}

/** The tab's live region and, for a selection it does not draw, a visible (not live) note. */
export function CallSelectionNotes({ view, sync, announcement, notDrawn }: {
  view: CallView;
  sync: TraceSync | undefined;
  announcement: string;
  notDrawn: string | null;
}) {
  if (!sync) return null;
  return (
    <>
      <p className="sr-only" aria-live="polite">{announcement}</p>
      {notDrawn && (
        <p
          data-testid={`${view.toLowerCase()}-not-drawn`}
          className="mb-2 rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-2 text-xs text-[var(--color-text-muted)]"
        >
          The selected event is not drawn here. {notDrawn}
          {sync.onOpenDetail && (
            <>
              {' '}
              <button
                type="button"
                className="text-[var(--color-accent)] hover:underline"
                onClick={() => sync.onOpenDetail!(sync.selectedKey)}
              >
                Open it in Events
              </button>
            </>
          )}
        </p>
      )}
    </>
  );
}
