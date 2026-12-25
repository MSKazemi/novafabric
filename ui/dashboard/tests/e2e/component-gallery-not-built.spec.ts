// The component gallery (dev/gallery/) is for the dev server: no built page or script holds it.
// Reads what the build wrote, so it also finds a gallery that came in by a way the source checks in
// tests/unit/component-gallery.test.tsx do not know.
import { expect, test } from '@playwright/test';
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = fileURLToPath(new URL('../..', import.meta.url));
const read = (path: string) => readFileSync(path, 'utf8');

/** The text and the route by which a build that holds the gallery is known. */
const MARKER = 'novafabric-component-gallery';
const ROUTE = '/dev/components';

function holding(dir: string): string[] {
  const files = (readdirSync(dir, { recursive: true }) as string[]).filter((f) => /\.(html|m?js|css)$/.test(f));
  expect(files.length, `${dir} has a build in it`).toBeGreaterThan(20);
  return files.filter((f) => read(join(dir, f)).includes(MARKER));
}

test('the check looks for what the gallery really carries', () => {
  expect(read(join(ROOT, 'dev/gallery/Gallery.tsx'))).toContain(`'${MARKER}'`);
  expect(read(join(ROOT, 'dev/gallery/integration.mjs'))).toContain(`'${ROUTE}'`);
});

test('no page or script of the build holds the gallery', async ({ request }) => {
  expect(holding(join(ROOT, 'dist'))).toEqual([]);
  expect(existsSync(join(ROOT, 'dist', ROUTE))).toBe(false);
  expect((await request.get(`${ROUTE}/`)).status()).toBe(404);
});

test('no file that `nova serve` and the wheel carry holds the gallery', () => {
  expect(holding(join(ROOT, '../../src/novafabric/serve/static'))).toEqual([]);
});
