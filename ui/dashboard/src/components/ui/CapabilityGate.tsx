/**
 * CapabilityGate (#283) — renders its children unless the server's
 * `/api/version` capability list says the feature's route is not mounted;
 * then renders the shared "not available here" state instead, so the view
 * never calls a route that is not there.
 *
 * While the first read is outstanding it renders a short "checking" line
 * (bounded by HOLD_MAX_MS), so the view never mounts and calls a route that
 * turns out to be absent. `unknown` (a server that predates /api/version, a
 * failed read, the hold expired) renders the children unchanged: the server stays authoritative and
 * answers the view's own calls, exactly as before this gate existed. A stale
 * answer (a later re-read of /api/version failed) is treated the same way: the
 * old answer may no longer hold, so the view mounts and the server decides.
 */
import type { ReactNode } from 'react';
import { isUnavailable, unavailableProps, useCapabilityStale, useCapabilityState, type GatedFeature } from '../../lib/featureGate';
import FeatureUnavailable from './FeatureUnavailable';

export default function CapabilityGate({ gate, children }: { gate: GatedFeature; children: ReactNode }) {
  const s = useCapabilityState(gate.capability);
  const stale = useCapabilityStale();
  if (stale) return <>{children}</>;
  if (isUnavailable(s)) return <FeatureUnavailable {...unavailableProps(gate, s)} />;
  // The first read has not answered: wait (bounded by HOLD_MAX_MS) rather than
  // mount the view, let it call a route that may be absent, and swap it out.
  if (s.state === 'pending') return <CapabilityPending />;
  return <>{children}</>;
}

/** Shown while the first `/api/version` read is outstanding (at most HOLD_MAX_MS). */
export function CapabilityPending() {
  return (
    <p role="status" data-testid="capability-pending" className="text-xs text-[var(--color-text-faint)] font-mono">
      Checking what this server serves…
    </p>
  );
}

/** Gate for a whole tab: a tab with no `gate` in lib/tabRegistry.ts is never gated. */
export function TabCapabilityGate({ gate, children }: { gate: GatedFeature | undefined; children: ReactNode }) {
  if (!gate) return <>{children}</>;
  return <CapabilityGate gate={gate}>{children}</CapabilityGate>;
}
