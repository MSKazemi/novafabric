import { loadFailureHeadline } from '../../lib/loadFailure';
import type { Suggestions } from '../../lib/useSuggestions';
import Button from './primitives/Button';
import { useStartAnnouncement } from './useStartAnnouncement';

/**
 * A failed background read said in one line, with a retry. `effect` says what the
 * reader is missing, so an absent list or figure is not taken for an empty one.
 */
export function LoadFailedNotice({ what, effect, error, retrying, onRetry }: {
  what: string;
  effect: string;
  error: string | null;
  /** True from the press of Retry until its read ends. */
  retrying: boolean;
  onRetry: () => void;
}) {
  // A read that succeeds takes the notice away without a word, and one that fails again
  // leaves its text as it was. So this stays mounted and says which.
  const { ref, pressed } = useStartAnnouncement(retrying, `Retry of ${what}: ${error === null ? 'loaded' : 'failed again'}.`);
  if (error === null) return null;
  return (
    <div
      role="status"
      data-testid="load-failed"
      className="flex flex-wrap items-center gap-2 text-[11px] text-[var(--color-text-muted)]"
    >
      <span>
        <span className="text-[var(--color-status-failure)]">{loadFailureHeadline(what, error)}</span> ({error}). {effect}
      </span>
      <Button ref={ref} size="sm" pending={retrying} onClick={() => { pressed(); onRetry(); }} aria-label={`Retry loading ${what}`}>Retry</Button>
    </div>
  );
}

/** Beside a field whose suggestions could not be read: the field works, the list is unknown. */
export default function SuggestionsNotice({ what, suggestions }: { what: string; suggestions: Suggestions }) {
  return (
    <LoadFailedNotice
      what={what}
      effect="Which ones exist is unknown, not none; you can still type a value."
      error={suggestions.error}
      retrying={suggestions.loading}
      onRetry={suggestions.retry}
    />
  );
}
