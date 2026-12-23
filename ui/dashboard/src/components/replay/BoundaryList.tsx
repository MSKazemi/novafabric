/** Runs live / served from the record / blocked, as a definition list. */
import { BOUNDARY_TERMS, type ReplayBoundary } from './boundary';

export default function BoundaryList({ boundary, label }: { boundary: ReplayBoundary; label: string }) {
  return (
    <dl aria-label={label} className="space-y-2 text-xs">
      {BOUNDARY_TERMS.map(([key, term]) => (
        <div key={key}>
          <dt className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-mono">{term}</dt>
          <dd className="mt-0.5 text-[var(--color-text-muted)]">{boundary[key]}</dd>
        </div>
      ))}
    </dl>
  );
}
