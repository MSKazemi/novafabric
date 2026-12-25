/** Keeps the token and state lists of docs/developer-guide.md equal to the code. */
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const SRC = join(process.cwd(), 'src');
const GUIDE = readFileSync(join(process.cwd(), '../../docs/developer-guide.md'), 'utf8');
const CSS = readFileSync(join(SRC, 'styles/tokens.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');

const section = GUIDE.split('### Console design tokens and state names')[1]?.split(/\n## /)[0] ?? '';
const [inUse = '', states = ''] = section.split('#### State names');
const tokensIn = (s: string) => [...s.matchAll(/`(--[\w-]+)`/g)].map((m) => m[1]!);
const declared = [...(CSS.match(/@theme\s*\{([\s\S]*?)\n\}/)?.[1] ?? '').matchAll(/^\s*(--[\w-]+)\s*:/gm)].map((m) => m[1]!);

describe('developer guide: design tokens and state names', () => {
  it('lists every declared token, and no other', () => {
    expect(declared.length).toBeGreaterThan(0);
    expect([...new Set(tokensIn(inUse))].sort()).toEqual([...declared].sort());
  });

  it('has one row per state token', () => {
    const rows = [...states.matchAll(/^\| `([\w-]+)` \|/gm)].map((m) => m[1]!);
    expect(rows.map((r) => `--color-state-${r}`).sort()).toEqual(
      declared.filter((t) => t.startsWith('--color-state-')).sort(),
    );
  });

  it('names only component files that exist', () => {
    const files = [...states.matchAll(/`((?:ui|dashboard|capsule|diff)\/[\w./-]+\.tsx?)`/g)].map((m) => m[1]!);
    expect(files.length).toBeGreaterThan(0);
    expect(files.filter((f) => !existsSync(join(SRC, 'components', f)))).toEqual([]);
  });
});
