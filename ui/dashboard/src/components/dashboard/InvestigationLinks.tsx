/**
 * Cross-links of the shared investigation context (#255): open the same run, and the same
 * recorded event, in another view. Each link is a real `<a href>` built from stable IDs only
 * (no token, prompt or replay output), so it also works from the keyboard, a screen reader,
 * "open in new tab" and a copied URL. A plain click stays in the app via `onOpen`.
 *
 * The run ID shown here comes from the URL or the run list. It says which run is being
 * investigated; it is not a statement that the run's recorded values are verified. Whether
 * a run's seal checks out is shown only by the Evidence (verification) view.
 */
import type { MouseEvent } from 'react';
import {
  INVESTIGATION_TARGET_LABEL,
  investigationHref,
  isValidRunId,
  parseEventParam,
  type InvestigationLinkContext,
  type InvestigationTarget,
} from '../../lib/investigationContext';

export interface InvestigationLinksProps {
  runId: string;
  eventKey?: string | null;
  /** Targets to offer, in order. The current view is shown but marked `aria-current`. */
  targets: readonly InvestigationTarget[];
  current?: InvestigationTarget;
  /** Names the run where a view shows two ("Run A"): the landmark and its lead text. */
  name?: string;
  /** In-app navigation. Without it the link navigates as a normal page load. */
  onOpen?: (target: InvestigationTarget, ctx: InvestigationLinkContext) => void;
  className?: string;
}

const LINK = 'px-2 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-accent)] hover:border-[var(--color-accent)] hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]';
const CURRENT = 'px-2 py-0.5 rounded border border-[var(--color-accent)] text-[var(--color-text)] font-medium';

/** A modified click (new tab/window, download) is the browser's, not ours. */
export function isPlainLeftClick(e: MouseEvent): boolean {
  return e.button === 0 && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey;
}

export default function InvestigationLinks({
  runId, eventKey, targets, current, name, onOpen, className,
}: InvestigationLinksProps) {
  // Fail closed: an ID that cannot name a run gets no links at all.
  if (!isValidRunId(runId)) return null;
  const event = parseEventParam(eventKey);
  const ctx: InvestigationLinkContext = { runId, eventKey: event };
  return (
    <nav
      aria-label={name ? `Investigation context, ${name}` : 'Investigation context'}
      data-testid="investigation-links"
      className={className ?? 'flex flex-wrap items-center gap-2 text-2xs'}
    >
      <span className="text-[var(--color-text-faint)]">
        {name ? `${name}:` : 'Investigating run'} <code className="font-mono text-[var(--color-text)] break-all">{runId}</code>
        {event && (
          <>
            {' '}· event <code className="font-mono text-[var(--color-text)] break-all">{event}</code>
          </>
        )}
      </span>
      <ul className="flex flex-wrap items-center gap-1.5" role="list">
        {targets.map((target) => {
          const label = INVESTIGATION_TARGET_LABEL[target];
          if (target === current) {
            return (
              <li key={target}>
                <span aria-current="page" className={CURRENT}>{label}</span>
              </li>
            );
          }
          return (
            <li key={target}>
              <a
                href={investigationHref(target, ctx)}
                className={LINK}
                onClick={(e) => {
                  if (!onOpen || !isPlainLeftClick(e)) return;
                  e.preventDefault();
                  onOpen(target, ctx);
                }}
              >
                {label}
                {target === 'lineage' && <span className="sr-only"> (opens the Lineage view on this run)</span>}
              </a>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
