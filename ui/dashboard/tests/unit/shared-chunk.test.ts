/**
 * The build puts small modules that several views share into one chunk. The list
 * is written by hand, so a renamed or moved file would drop out of it unnoticed.
 */
import { existsSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

import { DIGEST_INPUTS } from '../../scripts/frontend-digest.mjs';
import { SHARED_CHUNK, SHARED_MODULES } from '../../scripts/shared-chunk.mjs';

const SRC = resolve(__dirname, '../../src');
const modules = SHARED_MODULES as string[];
const test = (SHARED_CHUNK as { test: RegExp }).test;

describe('the shared chunk', () => {
  it('lists only modules that exist', () => {
    expect(modules.filter((m) => !existsSync(join(SRC, m)))).toEqual([]);
  });

  it('matches each listed module, with either path separator', () => {
    for (const m of modules) {
      expect(test.test(join('/repo/src', m)), m).toBe(true);
      expect(test.test(`C:\\repo\\src\\${m.replaceAll('/', '\\')}`), m).toBe(true);
    }
  });

  it('matches no neighbour of a listed module', () => {
    for (const other of ['lib/useQueryString.ts', 'lib/useQuery.test.ts', 'components/ui/ConfirmDialog.tsx']) {
      expect(test.test(join('/repo/src', other)), other).toBe(false);
    }
  });

  it('counts its list as an input of the build digest', () => {
    expect(DIGEST_INPUTS).toContain('scripts/shared-chunk.mjs');
  });
});
