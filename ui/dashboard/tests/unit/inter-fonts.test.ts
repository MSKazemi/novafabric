// @vitest-environment node
// The dashboard ships its own cut of the Inter variable font, weights 400 to 700
// (scripts/build-inter-fonts.py). These fail when the committed files no longer match the
// installed package, and when a screen asks for a weight the files do not carry.
import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const ROOT = resolve(__dirname, '../..');
const PACKAGE = join(ROOT, 'node_modules/@fontsource-variable/inter');
const OUT = join(ROOT, 'src/styles/inter');
const read = (path: string) => readFileSync(path, 'utf8');
const sha256 = (path: string) => createHash('sha256').update(readFileSync(path)).digest('hex');

const manifest = JSON.parse(read(join(OUT, 'manifest.json'))) as {
  version: string;
  files: Record<string, { source: string; sourceSha256: string; sha256: string }>;
};

const ranges = (css: string) => [...css.matchAll(/unicode-range: ([^;]+);/g)].map((m) => m[1]);

describe('the Inter font files', () => {
  const rebuild = 'run `uv run scripts/build-inter-fonts.py` again';

  it('were built from the installed package', () => {
    expect(manifest.version, rebuild).toBe(JSON.parse(read(join(PACKAGE, 'package.json'))).version);
    for (const [name, file] of Object.entries(manifest.files)) {
      expect(sha256(join(PACKAGE, 'files', file.source)), rebuild).toBe(file.sourceSha256);
      expect(sha256(join(OUT, name)), rebuild).toBe(file.sha256);
    }
    expect(readdirSync(OUT).filter((n) => n.endsWith('.woff2')).sort()).toEqual(Object.keys(manifest.files).sort());
  });

  // "extra" is left out on purpose: see SKIPPED_SUBSETS in the script.
  it('cover every subset of the package but "extra", at weights 400 to 700', () => {
    const css = read(join(ROOT, 'src/styles/inter.css'));
    const packaged = read(join(PACKAGE, 'index.css'))
      .split('@font-face')
      .filter((rule) => !rule.includes('inter-extra-wght'))
      .join('@font-face');
    expect(ranges(css), rebuild).toEqual(ranges(packaged));
    expect([...css.matchAll(/font-weight: ([^;]+);/g)].map((m) => m[1])).toEqual(
      ranges(css).map(() => '400 700'),
    );
    for (const name of Object.keys(manifest.files)) expect(css).toContain(`url(./inter/${name})`);
  });

  it('carry their licence', () => {
    expect(read(join(OUT, 'OFL.txt'))).toBe(read(join(PACKAGE, 'LICENSE')));
  });

  // The browser would fake a heavier or lighter weight, or silently use 400 or 700.
  it('are not asked for a weight they do not have', () => {
    const outside = new RegExp(
      [
        String.raw`\bfont-(?:thin|extralight|light|extrabold|black)\b`,
        String.raw`\bfont-\[[1-9]\d{2}\]`,
        String.raw`(?:font-weight|fontWeight)["']?\s*[:=]\s*[{"']*(?:[123]00|[89]00|lighter|bolder)\b`,
      ].join('|'),
    );
    const found: string[] = [];
    const walk = (dir: string) => {
      for (const entry of readdirSync(dir, { withFileTypes: true })) {
        const path = join(dir, entry.name);
        if (entry.isDirectory()) walk(path);
        else if (/\.(tsx?|astro|css)$/.test(entry.name) && outside.test(read(path))) found.push(path);
      }
    };
    walk(join(ROOT, 'src'));
    expect(found).toEqual([]);
  });
});
