/** Says that a list or a comparison is shown in part, and loads the next page on request. */
import type { ReactNode } from 'react';

/** The look of a button at the edge of the rows shown. */
export const BOUNDARY_BUTTON = 'rounded border border-[var(--color-border-strong)] px-2.5 py-1 text-xs font-medium text-[var(--color-text)] hover:bg-[var(--color-bg-raised)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]';

export default function PartNotice({ shown, more, children, details, role, testId = 'comparison-part' }: {
  shown: string;
  more?: { load: () => void; loading: boolean; error: string | null };
  children?: ReactNode;
  /** A list of reasons under the sentence. */
  details?: ReactNode;
  role?: 'status' | 'note';
  testId?: string;
}) {
  return (
    <div className="rounded border border-[var(--color-border-strong)] bg-[var(--color-bg-sunken)] px-3 py-2 text-xs text-[var(--color-text)]" role={role} data-testid={testId}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p><strong className="font-semibold">{shown}</strong> {children}</p>
        {more && (
          // Stays focusable while it loads, so the focus is not lost to the page.
          <button type="button" aria-disabled={more.loading} onClick={() => { if (!more.loading) more.load(); }} className={BOUNDARY_BUTTON}>
            {more.loading ? 'Loading…' : 'Load more'}
          </button>
        )}
      </div>
      {details}
      {more?.error && <p role="alert" className="mt-1 text-[var(--color-status-failure)]">{more.error}</p>}
    </div>
  );
}
