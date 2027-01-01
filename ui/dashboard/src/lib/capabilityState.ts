/**
 * Per-action capability states (#283, third slice).
 *
 * lib/featureGate.ts says whether the server mounts the routes behind a
 * capability (one read of `GET /api/version`, shared by every consumer). This
 * module turns that, plus the server's own answer to the action when there is
 * one, into the words a control shows. Pure: no fetch, no React, no timers.
 *
 * The vocabulary:
 *
 *   - `supported`      — the server lists the capability; the control is enabled.
 *   - `unsupported`    — the server's capability list leaves it out and the
 *                        name is not flag-dependent: this server release does
 *                        not mount the route. The control is disabled.
 *   - `not-configured` — left out, and the server says it depends on how
 *                        `nova serve` was started. The control is disabled.
 *   - `not-permitted`  — the server lists the action's route among the writes
 *                        the connected credential does not hold the scope for
 *                        (`access` in `/api/version`). The control is disabled
 *                        and names the scope. Only the server's own words lead
 *                        here; a server that does not send `access` is `unknown`
 *                        on this point and the control stays enabled.
 *   - `denied`         — the server refused the action itself (HTTP 401/403).
 *                        Shown as a refusal, never as "not found". The control
 *                        stays enabled: the server decides each request.
 *   - `unknown`        — nothing can be said: the first read has not answered,
 *                        the server predates `/api/version` (404), its answer
 *                        has no readable capability list, the read failed, or
 *                        its API contract predates the capability's name. The
 *                        control behaves exactly as it did before this module
 *                        existed: enabled, and the server answers.
 *   - `stale`          — the server gave a readable answer, but the latest
 *                        re-read (lib/featureGate.ts re-reads when the page is
 *                        shown again or the browser comes back online) got no
 *                        answer: the server may have stopped, restarted or
 *                        changed. Whatever the old answer said, the control is
 *                        enabled and says why; the server decides the request.
 *
 * Server authorization stays authoritative: a `supported` action can still be
 * refused, and the UI reports success only from the server's own answer.
 */
import { unavailableProps, type CapabilityState, type GatedFeature, type RouteRefusal } from './featureGate';

export const CAPABILITY_STATUSES = [
  'supported', 'unsupported', 'not-configured', 'not-permitted', 'denied', 'unknown', 'stale',
] as const;
export type CapabilityStatus = (typeof CAPABILITY_STATUSES)[number];

/** What a control for one action should do and say. */
export interface ActionAvailability {
  status: CapabilityStatus;
  /** False only for `unsupported`, `not-configured` and `not-permitted` (never for `stale`). */
  enabled: boolean;
  /** Why the action is unavailable or was refused, in words; null otherwise. */
  reason: string | null;
  /** The equivalent `nova` command, when one exists (checked against the CLI registry). */
  cli: string | null;
  /** Props for the shared "not available here" state, for `unsupported` / `not-configured`. */
  unavailable: ReturnType<typeof unavailableProps> | null;
}

/** The HTTP status of a refusal (401/403) read by shape from a thrown error or a failure value. */
export function refusalStatus(e: unknown): 401 | 403 | null {
  if (typeof e === 'number') return e === 401 || e === 403 ? e : null;
  const status = (e as { status?: unknown } | null)?.status;
  return status === 401 || status === 403 ? status : null;
}

/**
 * Pure: the vocabulary state for one route-capability state, the action's last
 * refusal, if any, and whether the capability answer is stale.
 */
export function capabilityStatus(
  gate: CapabilityState,
  refusal: 401 | 403 | null = null,
  stale = false,
): CapabilityStatus {
  if (refusal !== null) return 'denied';
  if (stale) return 'stale';
  switch (gate.state) {
    case 'available':
      return 'supported';
    case 'not-served':
      return 'unsupported';
    case 'not-enabled':
      return 'not-configured';
    default:
      // `pending` and `unknown`: no evidence either way.
      return 'unknown';
  }
}

function deniedReason(refusal: 401 | 403): string {
  return refusal === 401
    ? 'the server rejected the connected credential (HTTP 401). Reconnect with a valid token; the server decides again on the next try.'
    : 'the server refused this action for the connected credential (HTTP 403): it needs a wider scope. Ask an operator who holds that scope.';
}

function notPermittedReason(feature: GatedFeature, r: RouteRefusal): string {
  return `${feature.feature ?? 'this action'} needs the "${r.required}" scope; the connected credential holds "${r.held}". Connect with a credential that holds it.`;
}

/**
 * Pure: what the control for `feature` does, given the route-capability state
 * and — after the server answered the action — its refusal status (401/403).
 * `notPermitted` is what the server said about this credential up front; it
 * only counts for a route that is served, and a stale answer does not disable.
 */
export function actionAvailability(
  feature: GatedFeature,
  gate: CapabilityState,
  refusal: unknown = null,
  stale = false,
  notPermitted: RouteRefusal | null = null,
): ActionAvailability {
  const refused = refusalStatus(refusal);
  const status = capabilityStatus(gate, refused, stale);
  const cli = feature.cli ?? null;
  if (status === 'denied' && refused !== null) {
    return { status, enabled: true, reason: deniedReason(refused), cli, unavailable: null };
  }
  if (status === 'stale') {
    return {
      status,
      enabled: true,
      reason:
        "this server's capability list could not be re-read (it did not answer the last check), so what it serves may have changed. The server decides when you try.",
      cli,
      unavailable: null,
    };
  }
  if (gate.state === 'not-enabled' || gate.state === 'not-served') {
    const unavailable = unavailableProps(feature, gate);
    return { status, enabled: false, reason: unavailable.reason, cli, unavailable };
  }
  if (notPermitted) {
    return {
      status: 'not-permitted',
      enabled: false,
      reason: notPermittedReason(feature, notPermitted),
      cli,
      unavailable: null,
    };
  }
  return { status, enabled: true, reason: null, cli, unavailable: null };
}

/** The words on a disabled control: a missing scope is not a missing feature. */
export function disabledReason(a: ActionAvailability): string {
  const lead = a.status === 'not-permitted' ? 'Not permitted' : 'Not available on this server';
  return `${lead}: ${a.reason}`;
}

/**
 * Pure: the words for a failed read, so a refusal reads as a refusal and a route
 * the server does not have reads as that, never as a bare "Not Found".
 */
export function readFailureText(e: unknown): string {
  const message = e instanceof Error ? e.message : String(e);
  const refused = refusalStatus(e);
  if (refused !== null) return `Refused by the server (HTTP ${refused}): ${message}`;
  const status = (e as { status?: unknown } | null)?.status;
  if (status === 404 || status === 501) return `Not available on this server (HTTP ${status}): ${message}`;
  return message;
}
