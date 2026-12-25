/**
 * The component gallery (dev/gallery/) is complete, and it is in no build.
 *
 * Complete: every file in src/components/ui/ has its entry, and every state renders. A file cannot
 * say which states it has, so a missing state is found only for a variant that is a type
 * (`each` in dev/gallery/state.ts) and by the reviewer.
 *
 * In no build: here the sources, without building. The built pages and the wheel are read by
 * tests/e2e/component-gallery-not-built.spec.ts and
 * tests/packaging_metadata/test_serve_static_is_dashboard_only.py.
 */
import { compile } from '@tailwindcss/node';
import { Scanner } from '@tailwindcss/oxide';
import { cleanup, render, waitFor } from '@testing-library/react';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import config from '../../astro.config.mjs';
import { ASTRO } from '../../dev/gallery/astroStates';
import { GALLERY, GALLERY_MARKER, State } from '../../dev/gallery/Gallery';
import { GALLERY_ROUTE, componentGallery } from '../../dev/gallery/integration.mjs';

const ROOT = join(__dirname, '../..');
const UI = join(ROOT, 'src/components/ui');
const read = (path: string) => readFileSync(join(ROOT, path), 'utf8');
const list = (dir: string) =>
  (readdirSync(dir, { recursive: true }) as string[]).map((f) => f.replaceAll('\\', '/')).sort();

/** Files of components/ui/ with a component in them, and those the gallery shows. */
const components = list(UI).filter((f) => /\.(tsx|astro)$/.test(f));
const shown = [...Object.keys(GALLERY), ...Object.keys(ASTRO)].sort();

describe('the gallery shows every shared component', () => {
  it('has an entry for each file, and no entry without a file', () => {
    expect(components.length).toBeGreaterThan(40);
    expect(components.filter((f) => !shown.includes(f)), 'add their states in ui/dashboard/dev/gallery/').toEqual([]);
    expect(shown.filter((f) => !components.includes(f)), 'no such component: remove the entry').toEqual([]);
  });

  it('has a state in each entry', () => {
    const empty = [...Object.entries(GALLERY), ...Object.entries(ASTRO)].filter(([, s]) => Object.keys(s).length === 0);
    expect(empty.map(([file]) => file)).toEqual([]);
  });

  it('renders the .astro files on the page itself', () => {
    const page = read('dev/gallery/gallery.astro');
    for (const file of Object.keys(ASTRO)) expect(page).toContain(`components/ui/${file}'`);
  });
});

describe('every state renders', () => {
  beforeEach(() => {
    Element.prototype.scrollIntoView = vi.fn(); // jsdom has none; the command palette calls it
    vi.spyOn(console, 'error').mockImplementation(() => {}); // the error boundaries report what they catch
  });
  afterEach(() => { cleanup(); vi.restoreAllMocks(); });

  const states = Object.entries(GALLERY).flatMap(([file, all]) =>
    Object.entries(all).map(([name, state]) => ({ file, name, state })));

  it.each(states)('$file: $name', async ({ name, state }) => {
    const { container } = render(<State name={name} state={state} />);
    const box = container.querySelector('figure > div')!;
    if (state.nothing) expect(box).toBeEmptyDOMElement();
    else expect(box).not.toBeEmptyDOMElement();
  });

  const after = async (file: string, name: string, text: string) => {
    const { container } = render(<State name={name} state={GALLERY[file]![name]!} />);
    await waitFor(() => expect(container.querySelector('figure > div')).toHaveTextContent(text));
  };

  it('reaches the states that only a user action opens', async () => {
    await after('ActionButton.tsx', 'asks first, asking', 'It cannot be restored.');
    await after('CommandPalette.tsx', 'no match', 'No matches.');
    await after('CommandPalette.tsx', 'searching', 'Searching…');
    await after('CommandPalette.tsx', 'search failed', 'Search failed');
    await after('CopyButton.tsx', 'copied', 'Copied');
    await after('CopyButton.tsx', 'clipboard refused', 'Copy manually');
    await after('DataTable.tsx', 'sorted', '▲');
    await after('SuggestInput.tsx', 'open, filtered', 'run-20260102-090000-0001');
  });

  it('reaches the states that the server decides', async () => {
    await after('CapabilityGate.tsx', 'served', 'The view.');
    await after('CapabilityGate.tsx', 'not served by this release', 'does not serve this view');
    await after('CapabilityGate.tsx', 'needs a flag of nova serve', 'started without --topology');
  });
});

describe('the gallery is in no build', () => {
  type Setup = (options: { command: string; injectRoute: (route: { pattern: string }) => void }) => void;
  const setup = componentGallery().hooks['astro:config:setup'] as unknown as Setup;

  it('answers on the dev server and stops a build', () => {
    const injectRoute = vi.fn();
    setup({ command: 'dev', injectRoute });
    expect(injectRoute).toHaveBeenCalledWith(expect.objectContaining({ pattern: GALLERY_ROUTE }));

    injectRoute.mockClear();
    expect(() => setup({ command: 'build', injectRoute })).toThrow(/cannot be built/);
    for (const command of ['preview', 'sync']) setup({ command, injectRoute });
    expect(injectRoute).not.toHaveBeenCalled();
  });

  it('is unknown to the configuration the build uses', () => {
    const names = (config.integrations ?? []).flat().map((i) => (i ? i.name : ''));
    expect(names).toContain('@astrojs/react'); // the list is read
    expect(names).not.toContain(componentGallery().name);
    for (const file of ['astro.config.mjs', 'package.json']) expect(read(file)).not.toMatch(/gallery/i);
  });

  it('is not imported, copied or routed from src/ or public/', () => {
    const own = new RegExp(`dev/gallery|${GALLERY_MARKER}|${GALLERY_ROUTE}`);
    const files = ['src', 'public'].flatMap((dir) =>
      list(join(ROOT, dir)).map((f) => `${dir}/${f}`).filter((f) => /\.(tsx?|mjs|js|astro|html|css|mdx?)$/.test(f)));
    expect(files.length).toBeGreaterThan(100);
    expect(files.filter((f) => own.test(read(f)))).toEqual([]);
  });

  // Tailwind reads every file under ui/dashboard/, so a utility class used only in the gallery or
  // in its tests would add its rule to the stylesheet that ships.
  it('adds no rule to the stylesheet of the console', async () => {
    const scan = (...patterns: string[]) =>
      new Scanner({ sources: patterns.map((pattern) => ({ base: ROOT, pattern, negated: false })) }).scan();
    // One compiler: `build` keeps what it was given before, so the text changes only for a new rule.
    const compiler = await compile("@import 'tailwindcss'; @import './tokens.css';", {
      base: join(ROOT, 'src/styles'), onDependency: () => {},
    });
    const own = new Set(scan('src/**/*'));
    let css = compiler.build([...own]);
    expect(css).toContain('.inline-flex');
    const addsRule = (candidate: string) => {
      const next = compiler.build([candidate]);
      const added = next !== css;
      css = next;
      return added;
    };
    const guilty = scan('dev/gallery/**/*', 'tests/**/component-gallery*').filter((c) => !own.has(c) && addsRule(c));
    // The comparison can fail. In two pieces, because Tailwind reads this file too.
    expect(addsRule(['mt-[1234', 'px]'].join(''))).toBe(true);
    expect(guilty, 'use a plain rule in dev/gallery/gallery.css instead').toEqual([]);
  });
});
