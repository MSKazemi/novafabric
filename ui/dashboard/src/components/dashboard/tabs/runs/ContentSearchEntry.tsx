/**
 * The Runs tab's way into "Search inside runs": one button, and what the panel last showed.
 * The panel itself is loaded when it is first opened. Its form and results are kept here, so
 * opening a run from a result and coming back shows the same results without a new request.
 */
import { lazy, Suspense, useId, useRef, useState } from 'react';
import { Button } from '../../../ui/primitives';
import type { SearchSession } from './ContentSearchPanel';

const ContentSearchPanel = lazy(() => import('./ContentSearchPanel'));

export default function ContentSearchEntry({ onOpenRun }: { onOpenRun: (runId: string) => void }) {
  const [open, setOpen] = useState(false);
  const kept = useRef<SearchSession | null>(null);
  const aboutId = useId();
  const about = 'Finds text in what runs stored. The search box of the list matches ids and commands only.';
  return (
    <>
      <Button variant="secondary" size="sm" icon="search" onClick={() => setOpen(true)} aria-haspopup="dialog"
        aria-describedby={aboutId} title={about} className="shrink-0">
        Search inside runs
      </Button>
      <span id={aboutId} className="sr-only">{about}</span>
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
    </>
  );
}
