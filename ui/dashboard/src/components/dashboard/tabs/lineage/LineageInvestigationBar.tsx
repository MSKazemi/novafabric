/**
 * The Lineage view's side of the shared investigation context (#255): when the URL names a
 * run (`?run=`), show it with links back to the same run's Run, Events and Evidence
 * (verification) views, and say — from the loaded edges only — whether this page of
 * lineage touches it. A malformed `?run=` is reported and ignored, never looked up.
 */
import { useMemo } from 'react';
import type { LineageEdgeRecord } from '../../../../lib/fixtures';
import {
  useInvestigationContext,
  type InvestigationLinkContext,
  type InvestigationTarget,
} from '../../../../lib/investigationContext';
import InvestigationLinks from '../../InvestigationLinks';

export interface LineageInvestigationBarProps {
  /** The edges the tab loaded (before its search / type filters). */
  edges: readonly LineageEdgeRecord[];
  /** True when the store holds older edges than the loaded page. */
  truncated: boolean;
  onInvestigate?: (target: InvestigationTarget, ctx: InvestigationLinkContext) => void;
}

/** Loaded edges with the run's node (`run:<id>`) as an endpoint. */
export function edgesTouchingRun(edges: readonly LineageEdgeRecord[], runId: string): number {
  const node = `run:${runId}`;
  let n = 0;
  for (const e of edges) if (e.source === node || e.target === node) n += 1;
  return n;
}

export default function LineageInvestigationBar({ edges, truncated, onInvestigate }: LineageInvestigationBarProps) {
  const { run, eventKey } = useInvestigationContext();
  const runId = run.state === 'valid' ? run.runId : null;
  const touching = useMemo(() => (runId ? edgesTouchingRun(edges, runId) : 0), [edges, runId]);

  if (run.state === 'none') return null;
  if (run.state === 'malformed') {
    return (
      <p role="status" data-testid="lineage-investigation-malformed" className="rounded border border-[var(--color-border)] bg-[var(--color-bg-raised)] px-3 py-2 text-xs text-[var(--color-text-muted)]">
        The run ID in this link is not a valid run ID ({run.reason}), so it was ignored.
      </p>
    );
  }
  const targets: InvestigationTarget[] = eventKey ? ['run', 'events', 'evidence', 'lineage'] : ['run', 'evidence', 'lineage'];
  return (
    // Not a landmark of its own: the links inside are the "Investigation context" navigation.
    <div
      data-testid="lineage-investigation"
      className="rounded border border-[var(--color-border)] bg-[var(--color-bg-raised)] px-3 py-2 space-y-1"
    >
      <InvestigationLinks
        runId={run.runId}
        eventKey={eventKey}
        targets={targets}
        current="lineage"
        onOpen={onInvestigate}
      />
      {eventKey && (
        <p className="text-2xs text-[var(--color-text-faint)]" data-testid="lineage-investigation-event">
          Lineage records runs, assets and files, not single events: these edges are of the whole run, and
          show nothing about what the selected event used or caused.
        </p>
      )}
      <p className="text-2xs text-[var(--color-text-faint)]" data-testid="lineage-investigation-coverage">
        {touching > 0
          ? `${touching} loaded edge${touching === 1 ? '' : 's'} touch${touching === 1 ? 'es' : ''} this run.`
          : `No loaded edge touches this run${truncated ? ' — older edges were not loaded, so the store may still hold some' : ''}.`}
        {' '}Lineage edges are what capsules recorded; whether a capsule&apos;s seal verifies is shown only in Evidence (verification).
      </p>
    </div>
  );
}
