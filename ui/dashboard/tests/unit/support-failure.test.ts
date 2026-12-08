import { describe, expect, it } from 'vitest';
import { ServeTimeoutError } from '@/lib/api';
import { classifySupportFailure } from '@/lib/supportFailure';

describe('classifySupportFailure', () => {
  it.each([[401, 'unauthorized'], [403, 'forbidden']])('maps HTTP %i to %s', (status, kind) => {
    expect(classifySupportFailure(Object.assign(new Error('x'), { status }))).toBe(kind);
  });

  it('maps the client deadline error to timeout', () => {
    expect(classifySupportFailure(new ServeTimeoutError())).toBe('timeout');
  });

  it('does not call a cancelled request a timeout', () => {
    expect(classifySupportFailure(new DOMException('aborted', 'AbortError'))).toBeNull();
  });

  it('returns null for other HTTP statuses and plain errors', () => {
    expect(classifySupportFailure(Object.assign(new Error('x'), { status: 500 }))).toBeNull();
    expect(classifySupportFailure(Object.assign(new Error('x'), { status: 404 }))).toBeNull();
    expect(classifySupportFailure(new TypeError('Failed to fetch'))).toBeNull();
  });

  it('returns null for non-object values and never reads the message text', () => {
    expect(classifySupportFailure(null)).toBeNull();
    expect(classifySupportFailure(undefined)).toBeNull();
    expect(classifySupportFailure('401 Unauthorized')).toBeNull();
    expect(classifySupportFailure(new Error('timed out with 403'))).toBeNull();
  });
});
