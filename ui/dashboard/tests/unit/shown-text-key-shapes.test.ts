/** A record panel does not print a value shaped like a current vendor key. Every value is made up. */
import { describe, expect, it } from 'vitest';

import { holdsSecret } from '@/lib/shownText';

const BODY = `${'0f1e2d3c'.repeat(4)}_${'9a8b7c6d5e'}`;

describe('key shapes a record panel hides', () => {
  it.each(['pt', 'sk', 'tr'])('a LangSmith lsv2_%s_ key', (kind) => {
    expect(holdsSecret(`failed for ${['lsv2', kind, BODY].join('_')}`)).toBe(true);
  });

  it('a GitHub installation token written as an app id and a JSON Web Token', () => {
    const token = ['ghs', '123456', ['eyJhbGciOiJSUzI1NiJ9', 'eyJpc3MiOiJmYWtlIn0', 'NOTREAL'].join('.')].join('_');
    expect(holdsSecret(`failed for ${token}`)).toBe(true);
  });
});
