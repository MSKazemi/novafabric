/**
 * CapabilityGate (#283) — renders its children unless the server's
 * `/api/version` capability list says the feature's route is not mounted;
 * then renders the shared "not available here" state instead, so the view
 * never calls a route that is not there.
 *
 * `unknown` (still loading, a server that predates /api/version, a failed
 * read) renders the children unchanged: the server stays authoritative and
 * answers the view's own calls, exactly as before this gate existed.
 */
import type { ReactNode } from 'react';
import { isUnavailable, unavailableProps, useCapabilityState, type GatedFeature } from '../../lib/featureGate';
import FeatureUnavailable from './FeatureUnavailable';

export default function CapabilityGate({ gate, children }: { gate: GatedFeature; children: ReactNode }) {
  const s = useCapabilityState(gate.capability);
  if (isUnavailable(s)) return <FeatureUnavailable {...unavailableProps(gate, s)} />;
  return <>{children}</>;
}

/** Gate for a whole tab: a tab with no entry in TAB_CAPABILITY is never gated. */
export function TabCapabilityGate({ gate, children }: { gate: GatedFeature | undefined; children: ReactNode }) {
  if (!gate) return <>{children}</>;
  return <CapabilityGate gate={gate}>{children}</CapabilityGate>;
}
