/**
 * "Promote" on a selection moved a production asset to archived, a final state, without
 * asking. It now leaves production and archived assets as they are.
 */
import { describe, expect, it } from 'vitest';
import { bulkTargetFor } from '../../src/components/dashboard/tabs/registry/lifecycle';

describe('bulk promotion', () => {
  it.each(['production', 'archived'])('leaves a %s asset alone', status => {
    expect(bulkTargetFor(status)).toBeNull();
  });

  it.each([
    ['development', 'staging'],
    ['validated', 'staging'],
    ['pending_approval', 'staging'],
    ['staging', 'production'],
  ])('promotes a %s asset to %s', (status, target) => {
    expect(bulkTargetFor(status)).toBe(target);
  });
});
