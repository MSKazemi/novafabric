/**
 * Shared investigation context (#255).
 *
 * An investigation is about one run and, optionally, one recorded event of that run. Both
 * live in the URL as `?run=` and `?event=` — the keys the Run Explorer already owns
 * (ADR-0232 D2: the URL is the whole view state) — so the Run Explorer, its Integrity view
 * (the per-check verification list) and the Lineage explorer open on the same run, a link
 * reproduces the investigation, and moving between those views never drops the run.
 * The Evidence screen opens on the run alone, and the Diff tab takes it as `?run_a=`: neither
 * shows one event, so the event stays with the history entry that Back returns to.
 *
 * Rules this module enforces:
 * - The URL carries stable identifiers only. A link built here never contains a token, a
 *   prompt, or a transient replay result; `applyInvestigation` also deletes a stray `token`.
 * - Every reader validates. A hand-edited or malformed `?run=` is reported as malformed and
 *   is never sent to the server; it does not silently turn into "no run selected".
 * - A run ID from the URL is a claim about which run to open, not proof the run exists:
 *   whether it does is answered only by the server (see `classifyRunLookupError`).
 */
import { useEffect, useState } from 'react';
import { URL_STATE_CHANGED } from './useUrlState';

/** Longest run ID the dashboard accepts from a URL; NovaFabric run IDs are far shorter. */
export const MAX_RUN_ID_LENGTH = 200;
/** Longest event key accepted from a URL. Keys are `<stream>:<record id or #line>`. */
export const MAX_EVENT_KEY_LENGTH = 512;

/**
 * A run ID a link may carry: one URL path segment the server can address. Run IDs are
 * ULIDs today, but older or imported capsules may use other printable IDs, so this rejects
 * only what can never name a run: control characters, path separators, surrounding
 * whitespace and dot-only segments.
 */
const UNUSABLE_IN_RUN_ID = /[/\\\u0000-\u001f\u007f]/;
const EVENT_KEY_RE = /^[^\u0000-\u001f\u007f]+$/;

export type RunParam =
  | { state: 'none' }
  | { state: 'valid'; runId: string }
  | { state: 'malformed'; reason: string };

/** Validate a `?run=` value. Absent or empty is `none`; anything unusable is `malformed`. */
export function parseRunParam(raw: string | null | undefined): RunParam {
  if (raw === null || raw === undefined || raw === '') return { state: 'none' };
  if (raw.length > MAX_RUN_ID_LENGTH) {
    return { state: 'malformed', reason: `longer than ${MAX_RUN_ID_LENGTH} characters` };
  }
  if (UNUSABLE_IN_RUN_ID.test(raw)) {
    return { state: 'malformed', reason: 'contains a control character or a path separator' };
  }
  if (raw.trim() !== raw || /^\.+$/.test(raw)) {
    return { state: 'malformed', reason: 'is blank, padded with whitespace, or only dots' };
  }
  return { state: 'valid', runId: raw };
}

export function isValidRunId(raw: string): boolean {
  return parseRunParam(raw).state === 'valid';
}

/** Validate an `?event=` value; `null` when absent or unusable (the view then picks its default). */
export function parseEventParam(raw: string | null | undefined): string | null {
  if (!raw || raw.length > MAX_EVENT_KEY_LENGTH || !EVENT_KEY_RE.test(raw)) return null;
  return raw;
}

export interface InvestigationContext {
  run: RunParam;
  /** The selected recorded event of that run; `null` when none (or the run is not valid). */
  eventKey: string | null;
}

/** Read the investigation context from a query string (`window.location.search`). */
export function readInvestigationContext(search: string): InvestigationContext {
  let params: URLSearchParams;
  try {
    params = new URLSearchParams(search);
  } catch {
    return { run: { state: 'none' }, eventKey: null };
  }
  const run = parseRunParam(params.get('run'));
  return { run, eventKey: run.state === 'valid' ? parseEventParam(params.get('event')) : null };
}

/** Where an investigation link lands. */
export type InvestigationTarget = 'run' | 'events' | 'evidence' | 'lineage' | 'run-evidence' | 'compare';

/** The (frozen) dashboard tab id each target opens. */
export const INVESTIGATION_TARGET_TAB: Record<InvestigationTarget, 'runs' | 'lineage' | 'evidence' | 'diff'> = {
  run: 'runs',
  events: 'runs',
  evidence: 'runs',
  lineage: 'lineage',
  'run-evidence': 'evidence',
  compare: 'diff',
};

export const INVESTIGATION_TARGET_LABEL: Record<InvestigationTarget, string> = {
  run: 'Run',
  events: 'Events',
  evidence: 'Evidence (verification)',
  lineage: 'Lineage graph',
  'run-evidence': 'Evidence of this run',
  compare: 'Compare with another run',
};

/** The Runs inspector view each Runs-tab target opens (`?view=`); '' = the default Inspect view. */
const TARGET_VIEW: Record<'run' | 'events' | 'evidence', string> = {
  run: '',
  events: 'events',
  evidence: 'integrity',
};

export interface InvestigationLinkContext {
  runId: string;
  eventKey?: string | null;
}

export class InvalidInvestigationContext extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'InvalidInvestigationContext';
  }
}

/** Query keys that describe another investigation or must never travel in a link. */
const ALWAYS_DROP = ['token', 'run_ids', 'run_a', 'run_b', 'sub'] as const;

/**
 * Write the context for `target` into `params` (mutated and returned). Fails closed: an
 * invalid run ID throws instead of producing a link the server would be asked about.
 * Other keys of the destination tab (e.g. the Runs list filters) are kept.
 */
export function applyInvestigation(
  params: URLSearchParams,
  target: InvestigationTarget,
  ctx: InvestigationLinkContext,
): URLSearchParams {
  const run = parseRunParam(ctx.runId);
  if (run.state !== 'valid') {
    throw new InvalidInvestigationContext(
      run.state === 'malformed' ? `not a valid run ID: ${run.reason}` : 'no run ID given',
    );
  }
  const eventKey = parseEventParam(ctx.eventKey ?? null);
  for (const key of ALWAYS_DROP) params.delete(key);
  params.set('tab', INVESTIGATION_TARGET_TAB[target]);
  if (target === 'run-evidence' || target === 'compare') {
    // Another run can be chosen on these screens, so no view or event of this one rides along.
    for (const key of [...params.keys()]) {
      if (key === 'run' || key === 'event' || key === 'view' || key.startsWith('lineage_')) params.delete(key);
    }
    params.set(target === 'compare' ? 'run_a' : 'run', run.runId);
    return params;
  }
  params.set('run', run.runId);
  // An event key names a record of one run; `run` (a fresh start) does not keep it.
  if (eventKey && target !== 'run') params.set('event', eventKey);
  else params.delete('event');
  if (target === 'lineage') {
    // Lineage node IDs are `<kind>:<ref>`; a run node is `run:<run id>`.
    params.set('lineage_focus', `run:${run.runId}`);
  } else {
    // Lineage scope describes the Lineage tab; it must not ride along into Runs.
    for (const key of [...params.keys()]) if (key.startsWith('lineage_')) params.delete(key);
    const view = TARGET_VIEW[target];
    if (view) params.set('view', view);
    else params.delete('view');
  }
  return params;
}

/**
 * A relative link (`<pathname>?tab=…&run=…`) for `target`, carrying the investigation and
 * nothing else — safe to copy, bookmark or open in a new tab (the connection token stays in
 * this browser's storage, never in the link).
 */
export function investigationHref(
  target: InvestigationTarget,
  ctx: InvestigationLinkContext,
  pathname: string = typeof window === 'undefined' ? '/dashboard/' : window.location.pathname,
): string {
  return `${pathname}?${applyInvestigation(new URLSearchParams(), target, ctx).toString()}`;
}

export type RunLookupKind = 'not-found' | 'denied' | 'unavailable';

/**
 * Turn a failed run fetch into what the user is told. Only the HTTP status decides the
 * kind; the server's message is passed through as the detail, never reworded into success.
 */
export function classifyRunLookupError(e: unknown): { kind: RunLookupKind; status: number | null; detail: string } {
  const status = typeof (e as { status?: unknown })?.status === 'number' ? (e as { status: number }).status : null;
  const detail = e instanceof Error ? e.message : String(e);
  if (status === 404) return { kind: 'not-found', status, detail };
  if (status === 401 || status === 403) return { kind: 'denied', status, detail };
  return { kind: 'unavailable', status, detail };
}

/** The sentence shown for a failed lookup (prefixed by "Could not load run detail:"). */
export function runLookupMessage(kind: RunLookupKind | 'malformed', detail: string): string {
  switch (kind) {
    case 'not-found':
      return `no run with this ID is in the store (the link may be stale or the capsule deleted). ${detail}`;
    case 'denied':
      return `the server refused access to this run, so nothing from it is shown. ${detail}`;
    case 'malformed':
      return `the run ID in this link is not a valid run ID (${detail}), so nothing was requested.`;
    default:
      return detail;
  }
}

function readCurrentContext(): InvestigationContext {
  return readInvestigationContext(typeof window === 'undefined' ? '' : window.location.search);
}

/** The investigation context from the current URL, following Back/Forward and in-app navigation. */
export function useInvestigationContext(): InvestigationContext {
  const [ctx, setCtx] = useState<InvestigationContext>(readCurrentContext);
  useEffect(() => {
    const onChange = () => setCtx(readCurrentContext());
    window.addEventListener('popstate', onChange);
    window.addEventListener(URL_STATE_CHANGED, onChange);
    return () => {
      window.removeEventListener('popstate', onChange);
      window.removeEventListener(URL_STATE_CHANGED, onChange);
    };
  }, []);
  return ctx;
}
