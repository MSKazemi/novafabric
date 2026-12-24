/**
 * Alert → evidence references (issue #276, second slice, experimental).
 *
 * For one alert row: what it points to — a run, a recorded event of that run,
 * the run's evidence (seal verification), an alert rule — and, for each, either
 * a same-page link to the dashboard view that shows it or a sentence saying
 * which id the alert does not carry.
 *
 * Honesty rules this module holds:
 *  - A link is built only from an id in the alert row. A seal alert's row has
 *    two, kept apart: `failed_run`, the run view the server says opens exactly
 *    the directory that failed, and `claimed_run_id`, which is UNVERIFIED (the
 *    failed capsule's own manifest names it), so every link built from it is
 *    marked unverified.
 *  - When the server did not say which run the failed directory is, that is
 *    stated with its reason; no run id is taken from the path here.
 *  - Nothing is derived from `subject`: a seal alert's `capsule:<id>` is a
 *    digest of the signed payload, not a run id.
 *  - No alert carries a recorded-event key, an evidence-bundle id or a rule id,
 *    so those are reported as missing, never guessed. An Events link without
 *    an event key opens the run's Events view with nothing selected, and says so.
 *  - Every link names the capability its view needs, so the panel can say
 *    "not available here" instead of linking to a view the server cannot serve.
 */
import type { AlertRow } from '../../../lib/api';
import { FEATURE_CAPABILITY, type GatedFeature } from '../../../lib/featureGate';
import { investigationHref, type InvestigationTarget } from '../../../lib/investigationContext';

export type EvidenceKind = 'failed-run' | 'failed-evidence' | 'run' | 'event' | 'evidence' | 'rule';

export interface EvidenceRef {
  kind: EvidenceKind;
  /** What the reference is, in words (row heading). */
  label: string;
  /** The id the alert carries for it; null when it carries none. */
  id: string | null;
  /** What `id` is, when it is not what `label` names (e.g. "run id" on the Evidence row). */
  idLabel: string | null;
  /** Same-page link to the view that shows it; null when nothing can be opened. */
  href: string | null;
  /** Visible text of the link (null when there is no link). */
  linkText: string | null;
  /** In-app navigation target for the link; null when there is no link. */
  open: { target: InvestigationTarget; runId: string } | null;
  /** The id comes from a source the alert does not vouch for. */
  unverified: boolean;
  /** Which id is missing and why — set whenever the link, or a selection in it, is absent. */
  missing: string | null;
  /** A caveat about what the linked view shows, or other context. */
  note: string | null;
  /** The capability the linked view needs; null when there is no link. */
  gate: GatedFeature | null;
}

/** The Run Explorer views (Inspect, Events, Integrity) all read `/api/runs/…`. */
export const RUN_VIEW_GATE: GatedFeature = FEATURE_CAPABILITY.runExplorer;

const SEAL_EVENT = 'ops.seal.verify_failed';

/** A same-page investigation link, or null if the id cannot address a run (fail closed). */
function hrefFor(target: InvestigationTarget, runId: string | null): string | null {
  if (!runId) return null;
  try {
    return investigationHref(target, { runId });
  } catch {
    return null;
  }
}

/** The in-app target matching `hrefFor` (null exactly when it is null). */
function openFor(target: InvestigationTarget, runId: string | null): EvidenceRef['open'] {
  return hrefFor(target, runId) && runId ? { target, runId } : null;
}

/** The run view that opens exactly the directory that failed, or null when the server named none. */
export function failedRunId(row: AlertRow): string | null {
  const ref = row.failed_run;
  return ref?.state === 'held' && hrefFor('run', ref.run_id) ? ref.run_id : null;
}

/** Why the failed directory has no link, from the server's answer (or the lack of one). */
function noFailedRunSentence(row: AlertRow, dir: string): string {
  switch (row.failed_run?.state) {
    case undefined:
      return `This server does not report which of its runs ${dir} is, so it is not linked. A newer novafabric on the server does.`;
    case 'missing':
      return `No capsule is at ${dir} in this server's store now (it may have been moved or deleted), so there is nothing to open.`;
    case 'outside_store':
      return `${dir} is not directly inside this server's capsule store, so the dashboard cannot open it.`;
    case 'not_linkable':
      return `${dir} has no run view: it is or contains a link, or its name is not a plain run id.`;
    case 'unreadable':
      return `The server could not read its capsule store, so it is unknown whether it holds ${dir}.`;
    default:
      return `The server's answer for ${dir} was not understood, so it is not linked.`;
  }
}

/** The capsule that failed, by where it is stored: its run view and its Integrity checks. */
function failedCapsuleRefs(row: AlertRow, claimedRunId: string | null): EvidenceRef[] {
  const dir = typeof row.capsule_dir === 'string' && row.capsule_dir ? row.capsule_dir : null;
  if (row.event_type !== SEAL_EVENT || !dir) return [];
  const runId = failedRunId(row);
  const base = { id: runId, idLabel: null, unverified: false, gate: runId ? RUN_VIEW_GATE : null };
  const run: EvidenceRef = {
    ...base,
    kind: 'failed-run',
    label: 'Capsule that failed',
    href: hrefFor('run', runId),
    open: openFor('run', runId),
    linkText: runId ? 'Open the failed capsule' : null,
    missing: runId ? null : noFailedRunSentence(row, dir),
    note: runId
      ? `Opens ${dir} as it is now; it may have changed since the alert.` +
        (claimedRunId && claimedRunId !== runId
          ? ` Its capsule.yaml named a different run, ${claimedRunId}: do not treat that run as the one that failed without checking.`
          : '') +
        ' The alert records that the seal check failed, not why.'
      : null,
  };
  if (!runId) return [run];
  return [run, {
    ...base,
    kind: 'failed-evidence',
    label: 'Evidence of the capsule that failed',
    href: hrefFor('evidence', runId),
    open: openFor('evidence', runId),
    linkText: "Open the failed capsule's Integrity checks",
    missing: null,
    note: 'Nothing is verified until you press Verify there.',
  }];
}

function noRunSentence(row: AlertRow): string {
  if (row.event_type === SEAL_EVENT) {
    return (
      'The alert records no run id: the failed capsule\'s manifest named none, or the alert predates the field. ' +
      `Its subject ${row.subject || '(none)'} is a digest of the signed payload, not a run id, so no run is guessed from it.`
    );
  }
  return (
    `A ${row.event_type} alert is about a system condition (subject ${row.subject || 'not recorded'}), ` +
    'not one run, and records no run id.'
  );
}

/**
 * The evidence references of one alert. `claimedRunId` must already be checked
 * as a plain run ref (see `isSafeRunId`); pass null when the alert carries none
 * or carries one that is not safe to link.
 */
export function alertEvidenceRefs(row: AlertRow, claimedRunId: string | null): EvidenceRef[] {
  const runId = claimedRunId || null;
  const noRun = runId ? null : noRunSentence(row);
  const fd = row.first_divergence ?? null;
  const dir = typeof row.capsule_dir === 'string' && row.capsule_dir ? row.capsule_dir : null;
  const divergence = fd
    ? `the first evidence file that no longer matches the seal is ${fd.path} (${fd.reason || 'changed'}${fd.stream ? `, stream ${fd.stream}` : ''})`
    : null;

  const run: EvidenceRef = {
    kind: 'run',
    label: 'Run',
    id: runId,
    idLabel: null,
    href: hrefFor('run', runId),
    open: openFor('run', runId),
    linkText: runId ? 'Open in the Run Explorer' : null,
    unverified: runId !== null,
    missing: noRun,
    note: runId
      ? "Named by the failed capsule's own capsule.yaml, which the failed seal does not vouch for."
      : null,
    gate: runId ? RUN_VIEW_GATE : null,
  };

  const ownRecord = row.outcome === 'emitted'
    ? `This alert's own id (${row.id}) is its ops event in the local events log, not an event of a run.`
    : `This alert's own id (${row.id}) is its delivery record in the audit log, not an event of a run.`;
  const event: EvidenceRef = {
    kind: 'event',
    label: 'Recorded event',
    id: null,
    idLabel: null,
    href: hrefFor('events', runId),
    open: openFor('events', runId),
    linkText: runId ? "Open the run's Events view (no event selected)" : null,
    unverified: runId !== null,
    missing: runId
      ? `The alert names no recorded event of the run${divergence ? ` — the seal check compares whole files, and ${divergence}` : ''}, so no event is selected.`
      : 'No run id, so no recorded event can be opened.',
    note: ownRecord,
    gate: runId ? RUN_VIEW_GATE : null,
  };

  const evidenceNotes: string[] = [];
  if (runId) {
    evidenceNotes.push(
      `Checks the capsule the store holds for run ${runId}` +
        (dir ? `, which may not be the directory that failed (${dir})` : '') +
        '. Nothing is verified until you press Verify there.',
    );
  } else if (dir) {
    evidenceNotes.push(
      failedRunId(row)
        ? `The directory that failed is ${dir}: its Integrity checks are linked above.`
        : `The directory that failed is ${dir}. The dashboard opens runs by run id, not capsules by directory: use the verify command below.`,
    );
  }
  if (divergence) evidenceNotes.push(`Recorded with the alert: ${divergence}.`);
  const evidence: EvidenceRef = {
    kind: 'evidence',
    label: 'Evidence (verification)',
    id: runId,
    idLabel: runId ? 'run id' : null,
    href: hrefFor('evidence', runId),
    open: openFor('evidence', runId),
    linkText: runId ? "Open the run's Integrity checks" : null,
    unverified: runId !== null,
    missing: runId
      ? 'The alert carries no evidence bundle id.'
      : 'No run id, so no evidence view can be opened. The alert carries no evidence bundle id either.',
    note: evidenceNotes.length ? evidenceNotes.join(' ') : null,
    gate: runId ? RUN_VIEW_GATE : null,
  };

  const rule: EvidenceRef = {
    kind: 'rule',
    label: 'Alert rule',
    id: null,
    idLabel: null,
    href: null,
    open: null,
    linkText: null,
    unverified: false,
    missing:
      `Alerts carry no rule id: ${row.event_type} is raised by a built-in source for that event type, ` +
      'not by a configured rule, so there is no rule record to open.',
    note: row.endpoint_id ? `Routed to endpoint ${row.endpoint_id}.` : null,
    gate: null,
  };

  return [...failedCapsuleRefs(row, runId), run, event, evidence, rule];
}
