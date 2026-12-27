import { describe, expect, it } from 'vitest';

import { redactionFlash } from '../../src/components/dashboard/tabs/runs/SealedRedact';

describe('redactionFlash', () => {
  it('reports success when the derived copies were cleared', () => {
    expect(redactionFlash({ findings_count: 2, derived_copies_cleared: true })).toEqual({
      tone: 'success',
      text: 'Redaction proof rewritten — 2 findings',
    });
  });

  it('does not read as success when earlier text may remain', () => {
    const flash = redactionFlash({ findings_count: 1, derived_copies_cleared: false });

    expect(flash.tone).toBe('error');
    expect(flash.text).toContain('(1 finding)');
    expect(flash.text).toContain('may remain');
  });

  it('takes a server that sends no field as before', () => {
    expect(redactionFlash({ findings_count: 0 }).tone).toBe('success');
  });
});
