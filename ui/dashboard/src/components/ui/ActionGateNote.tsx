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
 *   - `stale` — why the answer may no longer hold, plus the CLI equivalent;
 *   - `supported` / `unknown` — nothing: the action behaves as before.
 */
import { useCapabilityStale, useCapabilityState, type GatedFeature } from '../../lib/featureGate';
import { actionAvailability, type ActionAvailability } from '../../lib/capabilityState';
import FeatureUnavailable from './FeatureUnavailable';

/** React hook: the availability of one action (`refusal` = the server's last answer to it, if a refusal). */
export function useActionAvailability(feature: GatedFeature, refusal: unknown = null): ActionAvailability {
  const gate = useCapabilityState(feature.capability);
  const stale = useCapabilityStale();
  return actionAvailability(feature, gate, refusal, stale);
}

export default function ActionGateNote({ id, availability }: { id?: string; availability: ActionAvailability }) {
  if (availability.unavailable) {
    return (
      <div id={id}>
        <FeatureUnavailable {...availability.unavailable} />
      </div>
    );
  }
  if (availability.status !== 'denied' && availability.status !== 'stale') return null;
  const denied = availability.status === 'denied';
  return (
    <div
      id={id}
      role="note"
      data-testid={denied ? 'action-denied' : 'action-stale'}
      className="space-y-1 text-[11px] text-[var(--color-text-muted)]"
    >
      <p>
        <span className="font-medium text-[var(--color-text)]">
          {denied ? 'Refused by the server: ' : 'Could not re-check this server: '}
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
