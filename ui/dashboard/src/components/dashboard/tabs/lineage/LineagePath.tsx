/**
 * "How is the selected node connected to the scope?" in words (#274). The path between the
 * scope focus and the selected node over the drawn edges (the same edges the outline opens),
 * one sentence per edge, each naming the edge as it was recorded. It prefers the one-direction
 * walk the hop count uses (`explainPath`) and says so when only a mixed-direction path exists.
 */
import { useMemo } from 'react';
import type { ScopeEdge } from '../../../../lib/lineageScope';
import { explainPath, pathSentences, pathSummary } from '../../../../lib/lineageOutline';

export default function LineagePath({ edges, from, to }: { edges: readonly ScopeEdge[]; from: string; to: string }) {
  const path = useMemo(() => explainPath(edges, from, to), [edges, from, to]);
  const steps = path?.steps ?? null;
  return (
    <section
      aria-label={`Path from ${from} to ${to}`}
      data-testid="lineage-path"
      className="rounded border border-[var(--color-border)] bg-[var(--color-bg-raised)] px-3 py-2 text-xs space-y-1"
    >
      <p className="text-[var(--color-text)]">{pathSummary(from, to, path)}</p>
      {steps && steps.length > 0 && (
        <ol className="list-decimal pl-5 space-y-0.5 font-mono text-[11px] text-[var(--color-text-muted)] break-all">
          {pathSentences(steps).map((s, i) => <li key={i}>{s}</li>)}
        </ol>
      )}
      <p className="text-[10px] text-[var(--color-text-faint)]">
        A path is a chain of recorded associations, not a chain of causes. It is found in the drawn edges only.
      </p>
    </section>
  );
}
