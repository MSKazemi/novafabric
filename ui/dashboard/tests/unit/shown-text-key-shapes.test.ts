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

describe('more vendor key shapes', () => {
  const body = 'Ab3dEf6hIj'.repeat(8);
  it.each([
    ['npm_', body.slice(0, 36)],
    ['pypi-' + 'AgE', body.slice(0, 60)],
    ['da' + 'pi', '0123456789abcdef'.repeat(2)],
    ['SG' + '.', `${body.slice(0, 22)}.${body.slice(0, 43)}`],
    ['GOC' + 'SPX-', body.slice(0, 28)],
    ['ya29' + '.', body.slice(0, 60)],
    ['hvs' + '.', body.slice(0, 40)],
    ['xai' + '-', body],
    ['sk-' + 'None-', body.slice(0, 40)],
    ['https://api.telegram.org/bot', `123456789:${body.slice(0, 35)}`],
    ['https://hooks.slack.com/services/', `T000/B000/${body.slice(0, 24)}`],
    ['https://discord.com/api/v10/webhooks/', `123456789012345678/${body.slice(0, 24)}`],
    ['https://outlook.office.com/webhook/', body.slice(0, 24)],
    ['123456789:' + 'AA', body.slice(0, 32)],
  ])('hides a value that starts %s', (prefix, rest) => {
    expect(holdsSecret(`failed for ${prefix}${rest}`)).toBe(true);
  });
});
