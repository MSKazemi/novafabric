/**
 * ActionGateNote (#283) — the visible reason beside a gated action.
 *
 * `useActionAvailability` reads the shared `/api/version` store
 * (lib/featureGate.ts, no extra request) and maps it through
 * lib/capabilityState.ts. The note renders:
 *
 *   - `unsupported` / `not-configured` — the shared "not available here" state
 *     (why, how to enable it, and the CLI equivalent);
 *   - `not-permitted` — the scope the action needs and the one held;
 *   - `denied` — the server's refusal in words, plus the CLI equivalent;
 *   - `stale` — why the answer may no longer hold, plus the CLI equivalent;
 *   - `supported` / `unknown` — nothing: the action behaves as before.
 */
import { useCapabilityStale, useCapabilityState, useRouteRefusal, type GatedFeature } from '../../lib/featureGate';
import { actionAvailability, type ActionAvailability, type CapabilityStatus } from '../../lib/capabilityState';
import FeatureUnavailable from './FeatureUnavailable';

/** React hook: the availability of one action (`refusal` = the server's last answer to it, if a refusal). */
export function useActionAvailability(feature: GatedFeature, refusal: unknown = null): ActionAvailability {
  const gate = useCapabilityState(feature.capability);
  const stale = useCapabilityStale();
  const notPermitted = useRouteRefusal(feature.route);
  return actionAvailability(feature, gate, refusal, stale, notPermitted);
}

const NOTES: Partial<Record<CapabilityStatus, { testId: string; lead: string }>> = {
  'not-permitted': { testId: 'action-not-permitted', lead: 'Not permitted: ' },
  denied: { testId: 'action-denied', lead: 'Refused by the server: ' },
  stale: { testId: 'action-stale', lead: 'Could not re-check this server: ' },
};

/**
 * The notes for several actions shown together. `stale` is about the server, not
 * one action, so it is said once.
 */
export function ActionGateNotes({ id, gates }: { id?: string; gates: readonly ActionAvailability[] }) {
  const stale = gates.find((g) => g.status === 'stale');
  const own = gates.filter((g) => g.status !== 'stale' && (g.unavailable || NOTES[g.status]));
  if (!stale && own.length === 0) return null;
  return (
    <div id={id} className="space-y-1">
      {stale && <ActionGateNote availability={{ ...stale, cli: null }} />}
      {own.map((g) => <ActionGateNote key={g.reason} availability={g} />)}
    </div>
  );
}

export default function ActionGateNote({ id, availability }: { id?: string; availability: ActionAvailability }) {
  if (availability.unavailable) {
    return (
      <div id={id}>
        <FeatureUnavailable {...availability.unavailable} />
      </div>
    );
  }
  const note = NOTES[availability.status];
  if (!note) return null;
  return (
    <div
      id={id}
      role="note"
      data-testid={note.testId}
      className="space-y-1 text-[11px] text-[var(--color-text-muted)]"
    >
      <p>
        <span className="font-medium text-[var(--color-text)]">
          {note.lead}
        </span>
        {availability.reason}
      </p>
      {availability.cli && (
        <p>
          <span className="font-medium text-[var(--color-text)]">CLI equivalent (on the server host): </span>
          <code className="font-mono text-[var(--color-text)]">{availability.cli}</code>
        </p>
      )}
    </div>
  );
}
