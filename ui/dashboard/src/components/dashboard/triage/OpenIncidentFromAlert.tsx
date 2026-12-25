/**
 * "Open incident from this alert" (issue #276, experimental).
 *
 * The one write the alert triage panel offers. It opens the same incident form
 * as the Incidents tab (`POST /api/incidents`, audited by the server) in a
 * dialog, with the alert's claimed run prefilled and marked unverified.
 *
 * Alerts themselves get no acknowledge, silence or assign actions: they are
 * derived from the audit log and events and have no state of their own here.
 * Silencing and escalation belong to the alert receiver (Alertmanager, PagerDuty…).
 *
 * Gating, in words, never by hiding silently:
 *   - the server does not serve incidents (`/api/version`) → the shared
 *     "not available here" state, with `nova incident open` as the CLI equivalent;
 *   - the credential lacks the scope `POST /api/incidents` needs (from
 *     `open_access` on `GET /api/incidents`) → a disabled button and the reason;
 *   - either answer unknown (older server, failed read) → the button is offered
 *     and the server's own answer is shown if it refuses.
 */
import { useEffect, useId, useState } from 'react';
import { api, type IncidentOpenAccess, type IncidentView } from '../../../lib/api';
import {
  FEATURE_CAPABILITY,
  isUnavailable,
  unavailableProps,
  useCapabilityState,
  type CapabilityState,
} from '../../../lib/featureGate';
import FeatureUnavailable from '../../ui/FeatureUnavailable';
import { CapabilityPending } from '../../ui/CapabilityGate';
import Modal from '../../ui/primitives/Modal';
import IncidentOpenForm, { type IncidentOpenFormProps } from '../incidents/IncidentOpenForm';

type Access = { state: 'loading' } | { state: 'known'; access: IncidentOpenAccess } | { state: 'unknown' };

/** Read `open_access` from the cheapest incidents read (one row). Null when the server does not report it. */
export async function loadIncidentOpenAccess(): Promise<IncidentOpenAccess | null> {
  const r = await api.incidentList(1);
  return r.open_access ?? null;
}

/** Why this credential may not open an incident, or null when it may (or nothing is known). */
export function openBlockedReason(access: IncidentOpenAccess | null): string | null {
  if (!access || access.permitted) return null;
  const needs = access.required_scope ? `the "${access.required_scope}" scope` : 'a scope this server does not report';
  const holds = access.held_scope ? `this credential holds "${access.held_scope}"` : 'this credential holds no recognised scope';
  return `Not permitted: opening an incident needs ${needs}; ${holds}. \`nova incident open\` still works in a terminal on the server host.`;
}

/** Same-page link to the Incidents tab. */
export function incidentsHref(): string {
  const p = new URLSearchParams({ tab: 'incidents' });
  return `${typeof window === 'undefined' ? '' : window.location.pathname}?${p.toString()}`;
}

export interface OpenIncidentFromAlertProps {
  /** The alert's event type, used for the prefilled title. */
  eventType: string;
  /** The alert's record id. */
  alertId: string;
  /** The run the alert claims (unverified), if any. */
  claimedRun: { runId: string; caveat: string } | null;
  /** Test seam: the `incidents` capability state instead of the shared store's answer. */
  capability?: CapabilityState;
  /** Test seam: how `open_access` is read. */
  loadAccess?: () => Promise<IncidentOpenAccess | null>;
  /** Test seam: the create call. */
  submit?: IncidentOpenFormProps['submit'];
}

const sectionTitle = 'text-2xs font-mono uppercase tracking-wider text-[var(--color-text-faint)] mb-2';
const linkClass = 'text-[var(--color-accent)] underline underline-offset-2 hover:no-underline focus-visible:outline focus-visible:outline-2';

export default function OpenIncidentFromAlert({
  eventType,
  alertId,
  claimedRun,
  capability,
  loadAccess = loadIncidentOpenAccess,
  submit,
}: OpenIncidentFromAlertProps) {
  const headingId = useId();
  const reasonId = useId();
  const live = useCapabilityState(FEATURE_CAPABILITY.incidentOpen.capability);
  const cap = capability ?? live;
  const [access, setAccess] = useState<Access>({ state: 'loading' });
  const [dialogOpen, setDialogOpen] = useState(false);
  const [opened, setOpened] = useState<IncidentView | null>(null);

  const served = !isUnavailable(cap) && cap.state !== 'pending';
  useEffect(() => {
    if (!served) return;
    let alive = true;
    loadAccess()
      .then((a) => { if (alive) setAccess(a ? { state: 'known', access: a } : { state: 'unknown' }); })
      // A failed read is not a refusal: the route enforces its own scope.
      .catch(() => { if (alive) setAccess({ state: 'unknown' }); });
    return () => { alive = false; };
    // loadAccess is stable for a given caller.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [served]);

  const blocked = access.state === 'known' ? openBlockedReason(access.access) : null;

  let body;
  if (isUnavailable(cap)) {
    body = <FeatureUnavailable {...unavailableProps(FEATURE_CAPABILITY.incidentOpen, cap)} />;
  } else if (cap.state === 'pending') {
    body = <CapabilityPending />;
  } else if (blocked) {
    body = (
      <div className="space-y-1">
        <button
          type="button"
          disabled
          aria-describedby={reasonId}
          className="px-2.5 py-1 text-xs rounded border border-[var(--color-border)] text-[var(--color-text-faint)] opacity-60 cursor-not-allowed"
        >
          Open incident from this alert…
        </button>
        <p id={reasonId} className="text-[var(--color-text-faint)]">{blocked}</p>
      </div>
    );
  } else {
    body = (
      <button
        type="button"
        onClick={() => setDialogOpen(true)}
        disabled={access.state === 'loading'}
        aria-busy={access.state === 'loading' || undefined}
        className="px-2.5 py-1 text-xs rounded border border-[var(--color-border)] text-[var(--color-text)] hover:border-[var(--color-border-strong)] disabled:opacity-60 disabled:cursor-not-allowed"
      >
        Open incident from this alert…
      </button>
    );
  }

  return (
    <section aria-labelledby={headingId} data-testid="triage-open-incident">
      <h4 id={headingId} className={sectionTitle}>Open an incident</h4>
      <p className="mb-2 text-[var(--color-text-muted)]">
        If this alert is a serious incident, record it: the form opens with
        {claimedRun ? ' the claimed run prefilled (not verified — keep it only if you have checked it)' : ' no run prefilled (the alert names none)'}.
        This changes an incident record and is written to the dashboard audit log. Acknowledging, silencing or
        assigning the alert itself is done in your alert receiver, not here.
      </p>
      {body}
      {/* Exists before the outcome, so the result is announced (WCAG 4.1.3). */}
      <p role="status" className="mt-2 text-[var(--color-text-muted)]">
        {opened && (
          <>
            Opened incident <code className="font-mono text-[var(--color-text)]">{opened.id}</code>.{' '}
            <a href={incidentsHref()} className={linkClass}>Show it in Incidents</a>
          </>
        )}
      </p>
      {dialogOpen && (
        <Modal title="Open incident from this alert" onClose={() => setDialogOpen(false)} widthClass="max-w-xl">
          <p className="mb-3 text-xs text-[var(--color-text-muted)]">
            From alert <code className="font-mono">{alertId}</code> ({eventType}). Same record as{' '}
            <code className="font-mono">nova incident open</code>; Esc cancels.
          </p>
          <IncidentOpenForm
            initialTitle={`Alert ${eventType}`}
            claimedRun={claimedRun}
            submit={submit}
            onOpened={(inc) => {
              setOpened(inc ?? null);
              setDialogOpen(false);
            }}
          />
        </Modal>
      )}
    </section>
  );
}
