/**
 * Mutating actions with their own capability name (contract 1.9): a server that
 * leaves one out disables its control, a server older than the name does not.
 */
import { describe, expect, it } from 'vitest';
import { actionAvailability } from '@/lib/capabilityState';
import { FEATURE_CAPABILITY, capabilityState, type GatedFeature } from '@/lib/featureGate';
import { CAPABILITY_LABELS, diagnoseContract } from '@/lib/versionContract';
import type { ServerVersionInfo } from '@/lib/api';

const ACTIONS: GatedFeature[] = [
  FEATURE_CAPABILITY.issueToken,
  FEATURE_CAPABILITY.sealBypass,
  FEATURE_CAPABILITY.erasureRequest,
  FEATURE_CAPABILITY.piiErase,
  FEATURE_CAPABILITY.assetRegister,
  FEATURE_CAPABILITY.assetPromote,
  FEATURE_CAPABILITY.captureLevelSet,
  FEATURE_CAPABILITY.policyCheck,
  FEATURE_CAPABILITY.policyTest,
  FEATURE_CAPABILITY.policySign,
  FEATURE_CAPABILITY.costAnalysis,
];

const gate = (feature: GatedFeature, api_contract: string, capabilities: string[]) => {
  const info = { version: '0.0.0', api_contract, capabilities, flag_dependent: [] } as unknown as ServerVersionInfo;
  const d = diagnoseContract({ kind: 'ok', info });
  return actionAvailability(feature, capabilityState(d, feature.capability));
};

describe.each(ACTIONS)('$feature', (feature) => {
  const all = Object.keys(CAPABILITY_LABELS);
  const without = all.filter((c) => c !== feature.capability);

  it('is enabled when the server serves it', () => {
    expect(gate(feature, '1.9', all)).toMatchObject({ status: 'supported', enabled: true });
  });

  it('is disabled, with a reason, when a server that knows the name leaves it out', () => {
    const a = gate(feature, '1.9', without);
    expect(a).toMatchObject({ status: 'unsupported', enabled: false });
    expect(a.reason).toContain(feature.capability);
  });

  it('stays enabled against a server older than the name', () => {
    expect(gate(feature, '1.8', without)).toMatchObject({ status: 'unknown', enabled: true });
  });
});
