/**
 * "More filters": the date range and the saved views, behind one button beside the sort list.
 * It opens by itself when a date comes into use, and never closes by itself; what the user
 * chose is kept in this browser. Closed with a date on, the date stays in words and can be
 * cleared. The content stays mounted while closed.
 */
import { useId, useRef, useState, type ReactNode } from 'react';

const KEY = 'novafabric.runs-more-filters';

function keptOpen(): boolean {
  try { return localStorage.getItem(KEY) === 'open'; } catch { return false; }
}

export default function MoreFilters({
  sort,
  since,
  until,
  onClearDates,
  children,
}: {
  /** The control that shares the button's line. */
  sort: ReactNode;
  since: string;
  until: string;
  onClearDates: () => void;
  children: ReactNode;
}) {
  const dated = Boolean(since || until);
  const [open, setOpen] = useState(() => dated || keptOpen());
  const [wasDated, setWasDated] = useState(dated);
  if (dated !== wasDated) {
    setWasDated(dated);
    if (dated) setOpen(true);
  }
  const panelId = useId();
  const toggleRef = useRef<HTMLButtonElement>(null);
  const toggle = () => {
    setOpen(!open);
    try { localStorage.setItem(KEY, open ? 'closed' : 'open'); } catch { /* not kept */ }
  };
  return (
    <>
      <div className="flex items-center gap-1.5 text-[10px]">
        {sort}
        <button
          ref={toggleRef}
          type="button"
          aria-expanded={open}
          aria-controls={panelId}
          onClick={toggle}
          className="inline-flex min-h-6 shrink-0 items-center gap-1 rounded border border-[var(--color-border)] px-2 py-0.5 text-[var(--color-text-muted)] hover:text-[var(--color-text)]"
        >
          More filters
          <span aria-hidden="true" className="font-mono">{open ? '▾' : '▸'}</span>
        </button>
      </div>
      <div id={panelId} hidden={!open} className="space-y-1.5">{children}</div>
      {!open && dated && (
        <p data-testid="runs-dates-on" className="flex flex-wrap items-center gap-1.5 text-[10px] text-[var(--color-text)]">
          Dates: {[since && `from ${since}`, until && `to ${until}`].filter(Boolean).join(' ')}
          <button
            type="button"
            onClick={() => { onClearDates(); toggleRef.current?.focus(); }}
            className="min-h-6 rounded border border-[var(--color-border)] px-1.5 text-[var(--color-text-muted)] hover:text-[var(--color-text)]"
          >
            Clear dates
          </button>
        </p>
      )}
    </>
  );
}
