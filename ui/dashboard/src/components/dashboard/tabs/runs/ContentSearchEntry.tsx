/**
 * The Runs tab's way into "Search inside runs": one button, and what the panel last showed.
 * The panel itself is loaded when it is first opened. Its form and results are kept here, so
 * opening a run from a result and coming back shows the same results without a new request.
 */
import { lazy, Suspense, useRef, useState } from 'react';
import { Button } from '../../../ui/primitives';
import type { SearchSession } from './ContentSearchPanel';

const ContentSearchPanel = lazy(() => import('./ContentSearchPanel'));

export default function ContentSearchEntry({ onOpenRun }: { onOpenRun: (runId: string) => void }) {
  const [open, setOpen] = useState(false);
  const kept = useRef<SearchSession | null>(null);
  return (
    <div className="shrink-0 border-b border-[var(--color-border)] px-3 py-1.5">
      <Button variant="secondary" size="sm" icon="search" onClick={() => setOpen(true)} aria-haspopup="dialog">
        Search inside runs
      </Button>
      <p className="mt-1 text-[10px] text-[var(--color-text-faint)]">
        Finds text in what runs stored. The box above searches ids and commands only.
      </p>
      {open && (
        <Suspense fallback={null}>
          <ContentSearchPanel
            session={kept.current}
            onSession={(s) => { kept.current = s; }}
            onClose={() => setOpen(false)}
            onOpenRun={(id) => {
              setOpen(false);
              onOpenRun(id);
            }}
          />
        </Suspense>
      )}
    </div>
  );
}
