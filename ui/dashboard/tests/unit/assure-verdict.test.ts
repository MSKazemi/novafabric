/**
 * How the integrity line of a `nova assure` report is worded.
 *
 * `unverifiable` covers a seal that cannot be read and a capsule without a seal on a host
 * where nobody can tell whether one was removed, so the line must not say that there is one.
 */
import { describe, it, expect } from 'vitest';
import { assureIntegrity } from '@/lib/assureVerdict';

const REMOVAL_NOT_CHECKED =
  'the NovaSeal configuration here cannot be used, so the log it names was not checked for '
  + 'this run and it cannot be ruled out that a seal was removed from this capsule';

describe('assureIntegrity', () => {
  it('does not claim a seal for an unverifiable capsule, and gives the reason', () => {
    const line = assureIntegrity({ integrity: 'unverifiable', integrity_detail: [REMOVAL_NOT_CHECKED] });
    expect(line).toEqual({
      text: `Integrity: FAIL — the seal, or its removal, cannot be checked: ${REMOVAL_NOT_CHECKED}`,
      tone: 'failure',
    });
    expect(line?.text).not.toContain('is present');
  });

  it.each(['digest_mismatch', 'seal_invalid', 'unbound_evidence', 'unverifiable'])(
    'shows %s as a failure',
    (integrity) => {
      const line = assureIntegrity({ integrity });
      expect(line?.tone).toBe('failure');
      expect(line?.text).toMatch(/^Integrity: FAIL — /);
    },
  );

  it('does not show an unsealed capsule as a failure', () => {
    const line = assureIntegrity({ integrity: 'unsealed' });
    expect(line?.tone).toBe('muted');
    expect(line?.text).not.toContain('FAIL');
  });

  it('says nothing when the report has no integrity state', () => {
    expect(assureIntegrity({})).toBeNull();
    expect(assureIntegrity({ integrity: 'not_checked' })).toBeNull();
  });
});
