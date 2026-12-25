/**
 * "What this alert points to" (issue #276, second slice, experimental).
 *
 * One row per evidence reference (run, recorded event, evidence, rule): a real
 * `<a href>` to the dashboard view that shows it when the alert carries the id,
 * otherwise a sentence naming the missing id. A link whose view the server does
 * not serve (its capability is absent from `/api/version`) is replaced by the
 * reason and how to enable it. While the capability read is pending or unknown
 * the link is shown: the destination view is not gated and the server answers.
 */
import { useId } from 'react';
import {
  isUnavailable,
  unavailableProps,
  useCapabilityState,
  type CapabilityState,
} from '../../../lib/featureGate';
import Badge from '../../ui/primitives/Badge';
import { isPlainLeftClick } from '../InvestigationLinks';
import type { InvestigationLinkContext, InvestigationTarget } from '../../../lib/investigationContext';
import type { EvidenceRef } from './evidenceRefs';

const linkClass = 'text-[var(--color-accent)] underline underline-offset-2 hover:no-underline focus-visible:outline focus-visible:outline-2';

export type RefDisplay =
  | { mode: 'link'; href: string }
  | { mode: 'unavailable'; reason: string; enable: string; enableNote: string; feature: string }
  | { mode: 'missing' };

/** Pure: what one reference shows for a given capability state of its view. */
export function refDisplay(ref: EvidenceRef, state: CapabilityState): RefDisplay {
  if (!ref.href || !ref.gate) return { mode: 'missing' };
  if (isUnavailable(state)) {
    const p = unavailableProps(ref.gate, state);
    return { mode: 'unavailable', reason: p.reason, enable: p.enable, enableNote: p.enableNote, feature: p.feature };
  }
  return { mode: 'link', href: ref.href };
}

type OpenFn = (target: InvestigationTarget, ctx: InvestigationLinkContext) => void;

function RefRow({ evidenceRef: ref, override, onOpen }: { evidenceRef: EvidenceRef; override?: CapabilityState; onOpen?: OpenFn }) {
  // Always read the shared store (hook order is fixed); a test may override the answer.
  const live = useCapabilityState(ref.gate?.capability ?? 'runs');
  const d = refDisplay(ref, override ?? live);
  return (
    <li className="rounded border border-[var(--color-border)] px-3 py-2 space-y-1" data-testid={`evidence-ref-${ref.kind}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-[var(--color-text)]">
          <span className="font-semibold">{ref.label}</span>
          {ref.id && (
            <>
              {' '}
              {ref.idLabel && <span className="text-[var(--color-text-muted)]">{ref.idLabel} </span>}
              <code className="font-mono break-all">{ref.id}</code>
            </>
          )}
          {ref.unverified && (
            <>
              {' '}<Badge tone="pending">not verified</Badge>
            </>
          )}
        </span>
        {d.mode === 'link' && (
          <a
            href={d.href}
            className={linkClass}
            onClick={(e) => {
              // A plain click stays in the app; a modified click (new tab, …) keeps the href.
              if (!onOpen || !ref.open || !isPlainLeftClick(e)) return;
              e.preventDefault();
              onOpen(ref.open.target, { runId: ref.open.runId });
            }}
            aria-label={`${ref.linkText}${ref.unverified ? ' (not verified)' : ''}: ${ref.label}${ref.id ? ` ${ref.id}` : ''}`}
          >
            {ref.linkText}
          </a>
        )}
      </div>
      {d.mode === 'unavailable' && (
        <p role="note" className="text-[var(--color-status-pending)]">
          Not available here: {d.feature} — {d.reason} To enable:{' '}
          <code className="font-mono">{d.enable}</code> ({d.enableNote}).
        </p>
      )}
      {ref.missing && (
        <p className="text-[var(--color-text-muted)]">
          <span className="font-medium text-[var(--color-text)]">Missing: </span>
          {ref.missing}
        </p>
      )}
      {ref.note && <p className="text-[var(--color-text-faint)]">{ref.note}</p>}
    </li>
  );
}

export interface EvidenceLinksProps {
  refs: readonly EvidenceRef[];
  /** Test seam: capability states by name, used instead of the shared store's answer. */
  capabilities?: Readonly<Record<string, CapabilityState>>;
  /** In-app navigation (the dashboard's investigation handler). Without it a link loads the page. */
  onOpen?: OpenFn;
}

export default function EvidenceLinks({ refs, capabilities, onOpen }: EvidenceLinksProps) {
  const headingId = useId();
  if (!refs.length) return null;
  return (
    <section aria-labelledby={headingId} data-testid="triage-evidence-links">
      <h4 id={headingId} className="text-2xs font-mono uppercase tracking-wider text-[var(--color-text-faint)] mb-2">
        What this alert points to
      </h4>
      <p className="mb-2 text-[var(--color-text-muted)]">
        Links are built only from ids the alert records and from the run this server says the failed directory
        is; a missing id is named, never guessed. Each link opens another view of this dashboard.
      </p>
      <ul className="space-y-2">
        {refs.map((r) => (
          <RefRow
            key={r.kind}
            evidenceRef={r}
            override={r.gate ? capabilities?.[r.gate.capability] : undefined}
            onOpen={onOpen}
          />
        ))}
      </ul>
    </section>
  );
}
