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
 *   - `denied`         — the server refused the action itself (HTTP 401/403).
 *                        Shown as a refusal, never as "not found". The control
 *                        stays enabled: the server decides each request.
 *   - `unknown`        — nothing can be said: the first read has not answered,
 *                        the server predates `/api/version` (404), its answer
 *                        has no readable capability list, the read failed, or
 *                        its API contract predates the capability's name. The
 *                        control behaves exactly as it did before this module
 *                        existed: enabled, and the server answers.
 *
 * There is no `stale` state: the `/api/version` answer is read once per server
 * for the life of the page and carries no timestamp, so there is no age to
 * judge it by. Adding one needs a freshness notion in versionContract.ts first.
 *
 * Server authorization stays authoritative: a `supported` action can still be
 * refused, and the UI reports success only from the server's own answer.
 */
import { unavailableProps, type CapabilityState, type GatedFeature } from './featureGate';

export const CAPABILITY_STATUSES = ['supported', 'unsupported', 'not-configured', 'denied', 'unknown'] as const;
export type CapabilityStatus = (typeof CAPABILITY_STATUSES)[number];

/** What a control for one action should do and say. */
export interface ActionAvailability {
  status: CapabilityStatus;
  /** False only for `unsupported` and `not-configured`. */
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

/** Pure: the vocabulary state for one route-capability state and the action's last refusal, if any. */
export function capabilityStatus(gate: CapabilityState, refusal: 401 | 403 | null = null): CapabilityStatus {
  if (refusal !== null) return 'denied';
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

/**
 * Pure: what the control for `feature` does, given the route-capability state
 * and — after the server answered the action — its refusal status (401/403).
 */
export function actionAvailability(
  feature: GatedFeature,
  gate: CapabilityState,
  refusal: unknown = null,
): ActionAvailability {
  const refused = refusalStatus(refusal);
  const status = capabilityStatus(gate, refused);
  const cli = feature.cli ?? null;
  if (status === 'denied' && refused !== null) {
    return { status, enabled: true, reason: deniedReason(refused), cli, unavailable: null };
  }
  if (gate.state === 'not-enabled' || gate.state === 'not-served') {
    const unavailable = unavailableProps(feature, gate);
    return { status, enabled: false, reason: unavailable.reason, cli, unavailable };
  }
  return { status, enabled: true, reason: null, cli, unavailable: null };
}
