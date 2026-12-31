// @vitest-environment node
/**
 * The map from the old tab ids, shortcuts and addresses to the five areas in
 * docs/dashboard.md is the one a reader migrates by, so it is held to the code:
 * a view or a query parameter that is added, moved or renamed fails here.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { TAB_REGISTRY } from '../../src/lib/tabRegistry';
import { RECORDS_PARAM } from '../../src/lib/recordsView';

const ROOT = resolve(fileURLToPath(new URL('.', import.meta.url)), '../..');
const DOC = readFileSync(resolve(ROOT, '../../docs/dashboard.md'), 'utf8');

/** The rows of the first table after a heading, without its two head lines, as cells. */
function rows(heading: string): string[][] {
  const start = DOC.indexOf(`\n${heading}\n`);
  if (start < 0) throw new Error(`docs/dashboard.md has no "${heading}"`);
  const lines = DOC.slice(start + heading.length + 2).split('\n');
  const first = lines.findIndex((l) => l.startsWith('|'));
  const end = lines.findIndex((l, i) => i > first && !l.startsWith('|'));
  return lines.slice(first + 2, end).map((l) => l.split('|').slice(1, -1).map((c) => c.trim().replace(/`/g, '')));
}

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const path = join(dir, e.name);
    if (e.isDirectory()) return sources(path);
    return /\.tsx?$/.test(e.name) ? [readFileSync(path, 'utf8')] : [];
  });
}

/** Every query parameter the console's own code names when it reads or writes the address. */
function parameterNames(): Set<string> {
  const names = new Set<string>(['tab', RECORDS_PARAM]);
  const readers = [
    /useUrlState(?:<[^>]*>)?\(\s*'([a-z_]+)'/g,
    /\b(?:q|params)\.(?:get|set|has)\('([a-z_]+)'/g,
    /\bfromAddress\('([a-z_]+)'/g,
    /URLSearchParams\([^)]*\)\.get\('([a-z_]+)'/g,
    /^const KEY_[A-Z]+ = '([a-z_]+)';/gm,
  ];
  const writers = /writeUrlParams\(\s*\{([^}]*)\}/g;
  for (const text of [...sources(resolve(ROOT, 'src/components')), ...sources(resolve(ROOT, 'src/lib'))]) {
    for (const reader of readers) for (const m of text.matchAll(reader)) names.add(m[1]);
    for (const m of text.matchAll(writers)) for (const key of m[1].matchAll(/(?:^|,)\s*([a-z_]+)\s*(?=[:,]|$)/g)) names.add(key[1]);
  }
  return names;
}

describe('the navigation map in docs/dashboard.md', () => {
  it('lists every view once, with its shortcut, its area and its classic group', () => {
    const want = TAB_REGISTRY.map((t) => [
      `?tab=${t.id}`, `g ${t.shortcut}`, t.label,
      t.section ? `${t.destination}: ${t.section}` : t.destination, t.group,
    ]);
    const got = rows('#### Where each old link and shortcut leads');
    const byId = (a: string[], b: string[]) => a[0].localeCompare(b[0]);
    expect([...got].sort(byId)).toEqual([...want].sort(byId));
  });

  it('lists every query parameter the console reads or writes, and no other', () => {
    const documented = rows('#### What travels in the address').flatMap((r) => r[0].split(',').map((n) => n.trim()));
    expect(documented.filter((n, i) => documented.indexOf(n) !== i)).toEqual([]);
    expect(documented.sort()).toEqual([...parameterNames()].sort());
  });
});
