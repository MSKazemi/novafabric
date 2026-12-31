/**
 * The server lists the routes it refuses this sign-in. A run action without its route
 * stayed enabled for a credential that could only be refused.
 */
import { describe, expect, it } from 'vitest';

import { actionAvailability, disabledReason } from '@/lib/capabilityState';
import { FEATURE_CAPABILITY, capabilityState, routeRefusal } from '@/lib/featureGate';

const REFUSED = {
  'POST /api/evidence/{run_id}': 'operate',
  'POST /api/runs/{run_id}/replay/forensic': 'admin',
  'POST /api/runs/{run_id}/replay/dry-run': 'operate',
  'POST /api/runs/{run_id}/replay/semantic': 'admin',
  'POST /api/runs/{run_id}/replay/exact': 'admin',
  'POST /api/runs/{run_id}/redact': 'admin',
  'DELETE /api/runs/{run_id}': 'admin',
};
const DIAGNOSIS = { access: { held_scope: 'read', refused: REFUSED } } as unknown as Parameters<typeof routeRefusal>[0];

describe('run actions for a read sign-in', () => {
  it.each([
    'runEvidenceExport', 'runReplay', 'runDryRun', 'runSemantic', 'runExact', 'runRedact', 'runDelete',
  ] as const)('%s is refused by the scope it needs', (key) => {
    const feature = FEATURE_CAPABILITY[key];
    const refusal = routeRefusal(DIAGNOSIS, feature.route);
    expect(refusal?.held).toBe('read');

    const gate = actionAvailability(feature, capabilityState(null, feature.capability), null, false, refusal);
    expect(gate).toMatchObject({ status: 'not-permitted', enabled: false });
    expect(disabledReason(gate).startsWith('Not permitted: ')).toBe(true);
  });
});
