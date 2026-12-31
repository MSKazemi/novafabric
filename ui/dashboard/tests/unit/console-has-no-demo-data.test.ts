/**
 * The demo records of the public showcase pages must stay out of the console:
 * the wheel ships every file the dashboard page reaches, and a component that
 * falls back to a demo record would draw made-up data in place of the user's.
 */
import { existsSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const SRC = resolve(__dirname, '../../src');

/** Static, re-exporting and dynamic imports. `import type` and `export type` are erased. */
const IMPORT =
  /^\s*(?:import|export)(?!\s+type\b)(?:[\s\w{},*]*?\bfrom)?\s*['"]([^'"]+)['"]|\bimport\(\s*['"]([^'"]+)['"]\s*\)/gm;

function sourceFile(from: string, specifier: string): string | null {
  const target = specifier.split('?')[0];
  let base: string;
  if (target.startsWith('@/')) base = join(SRC, target.slice(2));
  else if (target.startsWith('.')) base = resolve(dirname(from), target);
  else return null;
  const candidates = [base, `${base}.ts`, `${base}.tsx`, join(base, 'index.ts'), join(base, 'index.tsx')];
  return candidates.find((c) => existsSync(c) && statSync(c).isFile()) ?? null;
}

function reachedFrom(entry: string): string[] {
  const seen = new Set<string>([entry]);
  const queue = [entry];
  while (queue.length > 0) {
    const file = queue.shift()!;
    if (!/\.(?:astro|tsx?|mjs|js)$/.test(file)) continue;
    for (const match of readFileSync(file, 'utf8').matchAll(IMPORT)) {
      const next = sourceFile(file, match[1] ?? match[2]);
      if (next && !seen.has(next)) {
        seen.add(next);
        queue.push(next);
      }
    }
  }
  return [...seen].map((file) => relative(SRC, file));
}

describe('the console build', () => {
  const reached = reachedFrom(join(SRC, 'pages/dashboard.astro'));

  it('is followed from the dashboard page into its views', () => {
    expect(reached).toContain('components/dashboard/tabs/runs/RunInspector.tsx');
    expect(reached).toContain('components/capsule/CapsuleInspector.tsx');
    expect(reached).toContain('components/lineage/LineageGraph.tsx');
    expect(reached).toContain('components/registry/RegistryBrowser.tsx');
  });

  it('reaches no showcase demo record', () => {
    const demo = reached.filter(
      (file) => file === 'lib/fixtures.ts' || file.startsWith('data/fixtures') || file.startsWith('components/showcase'),
    );
    expect(demo).toEqual([]);
  });

  it('carries no sample written inside a component', () => {
    const carrying = reached.filter((file) => /Showcase sample/i.test(readFileSync(join(SRC, file), 'utf8')));
    expect(carrying).toEqual([]);
  });
});
