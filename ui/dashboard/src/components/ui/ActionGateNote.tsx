/**
 * ActionGateNote (#283) — the visible reason beside a gated action.
 *
 * `useActionAvailability` reads the shared `/api/version` store
 * (lib/featureGate.ts, no extra request) and maps it through
 * lib/capabilityState.ts. The note renders:
 *
 *   - `unsupported` / `not-configured` — the shared "not available here" state
 *     (why, how to enable it, and the CLI equivalent);
 *   - `denied` — the server's refusal in words, plus the CLI equivalent;
 *   - `supported` / `unknown` — nothing: the action behaves as before.
 */
import { useCapabilityState, type GatedFeature } from '../../lib/featureGate';
import { actionAvailability, type ActionAvailability } from '../../lib/capabilityState';
import FeatureUnavailable from './FeatureUnavailable';

/** React hook: the availability of one action (`refusal` = the server's last answer to it, if a refusal). */
export function useActionAvailability(feature: GatedFeature, refusal: unknown = null): ActionAvailability {
  return actionAvailability(feature, useCapabilityState(feature.capability), refusal);
}

export default function ActionGateNote({ id, availability }: { id?: string; availability: ActionAvailability }) {
  if (availability.unavailable) {
    return (
      <div id={id}>
        <FeatureUnavailable {...availability.unavailable} />
      </div>
    );
  }
  if (availability.status !== 'denied') return null;
  return (
    <div id={id} role="note" data-testid="action-denied" className="space-y-1 text-[11px] text-[var(--color-text-muted)]">
      <p>
        <span className="font-medium text-[var(--color-text)]">Refused by the server: </span>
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
