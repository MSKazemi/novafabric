/**
 * The capsule schema's `partial` status (an interrupted stream) is one an adapter records, so
 * the run lists can be filtered on it.
 */
import { describe, expect, it } from 'vitest';
import { STATUS_FILTERS } from '../../src/components/dashboard/tabs/runs/viewState';
import schema from '../../src/data/schemas/run-capsule.schema.json';

describe('run status filters', () => {
  it('offer every status a capsule may record', () => {
    for (const status of schema.properties.status.enum) expect(STATUS_FILTERS).toContain(status);
  });
});
