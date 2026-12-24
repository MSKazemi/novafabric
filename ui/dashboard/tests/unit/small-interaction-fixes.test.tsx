/**
 * Small interaction fixes: a 401 from one route no longer signs the user out on its
 * own, a capsule path is copied instead of linked as `file://`, form fields keep a
 * focus ring, the command palette reads assets and incidents once per opening, and
 * shell quoting lives in `lib/shell.ts`.
 */
import { render, screen } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import CaptureTab from '@/components/dashboard/tabs/CaptureTab';
import { createPaletteSearch } from '@/components/dashboard/commands/paletteSearch';
import { api, getConnection, onAuthChange, setConnection } from '@/lib/api';
import { shellQuote, splitCommandLine } from '@/lib/shell';

const BASE = 'http://127.0.0.1:4321';
const TOKEN = 'tok-SECRET-123';
const src = (path: string) => readFileSync(join(__dirname, '../../src', path), 'utf8');

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('a 401 answer', () => {
  const changed = vi.fn();
  let off: () => void;

  beforeEach(() => {
    changed.mockReset();
    off = onAuthChange(changed);
    setConnection(TOKEN, BASE);
  });
  afterEach(() => off());

  /** Every route answers 401 except the probe, which answers `probe()`. */
  function serve(probe: () => Response | Promise<Response>) {
    const fetch = vi.fn(async (url: string) =>
      new URL(url).pathname === '/api/version' ? probe() : new Response('{}', { status: 401 }));
    vi.stubGlobal('fetch', fetch);
    return () => fetch.mock.calls.filter(([url]) => new URL(url).pathname === '/api/version').length;
  }

  it('keeps the connection when the credential is still accepted', async () => {
    serve(() => new Response('{}', { status: 200 }));
    await expect(api.doctor()).rejects.toMatchObject({ status: 401, message: expect.stringContaining('still signed in') });
    expect(getConnection().token).toBe(TOKEN);
    expect(changed).not.toHaveBeenCalled();
  });

  it('ends the session once when the probe is refused too, however many requests failed', async () => {
    const probes = serve(() => new Response('{}', { status: 401 }));
    const results = await Promise.allSettled([api.doctor(), api.incidentList()]);
    for (const r of results) {
      expect(r).toMatchObject({ status: 'rejected', reason: { message: expect.stringContaining('session expired') } });
    }
    expect(probes()).toBe(1);
    expect(changed).toHaveBeenCalledTimes(1);
    expect(getConnection().token).toBeNull();
  });

  it('ends the session on a server that has no probe route', async () => {
    serve(() => new Response('{}', { status: 404 }));
    await expect(api.doctor()).rejects.toMatchObject({ status: 401 });
    expect(getConnection().token).toBeNull();
  });

  it('keeps the connection when the probe gets no answer', async () => {
    serve(() => Promise.reject(new TypeError('network')));
    await expect(api.doctor()).rejects.toMatchObject({ status: 401 });
    expect(getConnection().token).toBe(TOKEN);
  });

  it('does not clear a connection that replaced the refused one', async () => {
    serve(() => {
      setConnection('tok-NEW', BASE);
      return new Response('{}', { status: 401 });
    });
    await expect(api.doctor()).rejects.toMatchObject({ status: 401 });
    expect(getConnection().token).toBe('tok-NEW');
    expect(changed).not.toHaveBeenCalled();
  });

  it('is confirmed the same way for a request that is not a plain read', async () => {
    serve(() => new Response('{}', { status: 200 }));
    await expect(api.exportEvidenceCart([], { accept_unresolved: false })).rejects.toMatchObject({ status: 401 });
    expect(getConnection().token).toBe(TOKEN);
  });
});

describe('a recent capsule in the Capture tab', () => {
  it('offers to copy its path, not a file:// link', async () => {
    vi.spyOn(api, 'listRuns').mockResolvedValue({
      runs: [{ run_id: 'run-123', capsule_path: '/srv/capsules/run-123' }],
    } as unknown as Awaited<ReturnType<typeof api.listRuns>>);
    vi.spyOn(api, 'listAdapters').mockResolvedValue({ adapters: [] } as unknown as Awaited<ReturnType<typeof api.listAdapters>>);
    const { container } = render(<CaptureTab />);
    expect(await screen.findByRole('button', { name: 'Copy path /srv/capsules/run-123' })).toBeInTheDocument();
    expect(container.querySelector('a[href^="file:"]')).toBeNull();
  });
});

/** `css` without its `@layer … { }` blocks: what is left wins over every Tailwind utility. */
function unlayered(css: string): string {
  let out = css.replace(/\/\*[\s\S]*?\*\//g, '');
  for (let at = out.search(/@layer\s+\w+\s*\{/); at !== -1; at = out.search(/@layer\s+\w+\s*\{/)) {
    let depth = 0;
    let end = out.indexOf('{', at);
    do { depth += out[end] === '{' ? 1 : out[end] === '}' ? -1 : 0; end++; } while (depth > 0 && end < out.length);
    out = out.slice(0, at) + out.slice(end);
  }
  return out;
}

describe('a focused form field', () => {
  it('has an outline that a focus:outline-none utility cannot remove', () => {
    const css = unlayered(src('styles/global.css'));
    expect(css).toMatch(
      /input:focus-visible,\s*select:focus-visible,\s*textarea:focus-visible\s*\{[^}]*outline:\s*2px solid var\(--color-accent\)/,
    );
  });
});

describe('the command palette search', () => {
  const asset = { id: 'a1', name: 'planner', version: '1.0' };
  const incident = { id: 'i1', title: 'planner outage' };

  function stub() {
    const runs = vi.spyOn(api, 'searchRuns').mockResolvedValue({ items: [] } as never);
    const assets = vi.spyOn(api, 'listAssets').mockResolvedValue({ assets: [asset] } as never);
    const incidents = vi.spyOn(api, 'incidentList').mockResolvedValue({ incidents: [incident] } as never);
    return { runs, assets, incidents };
  }

  it('reads assets and incidents once for all the queries of one opening', async () => {
    const calls = stub();
    const search = createPaletteSearch(vi.fn(), vi.fn());
    await search('pla');
    const found = await search('plan');
    expect(found.map(c => c.id)).toEqual(['ent:asset:a1', 'ent:incident:i1']);
    expect(calls.runs).toHaveBeenCalledTimes(2);
    expect(calls.assets).toHaveBeenCalledTimes(1);
    expect(calls.incidents).toHaveBeenCalledTimes(1);
  });

  it('reads again for the next opening, and after a failed read', async () => {
    const calls = stub();
    calls.assets.mockRejectedValueOnce(new Error('503'));
    const search = createPaletteSearch(vi.fn(), vi.fn());
    await expect(search('pla')).rejects.toMatchObject({ partial: [{ id: 'ent:incident:i1' }] });
    expect((await search('plan')).map(c => c.id)).toEqual(['ent:asset:a1', 'ent:incident:i1']);
    await createPaletteSearch(vi.fn(), vi.fn())('pla');
    expect(calls.assets).toHaveBeenCalledTimes(3);
    expect(calls.incidents).toHaveBeenCalledTimes(2);
  });

  it('is rebuilt by the app each time the palette opens', () => {
    expect(src('components/dashboard/DashboardApp.tsx')).toMatch(
      /createPaletteSearch\(handleOpenRun, handleOpenEntity\),\s*\[showPalette,/,
    );
  });
});

describe('shell helpers', () => {
  it('quote and split', () => {
    expect(shellQuote("a b'c")).toBe(`'a b'\\''c'`);
    expect(splitCommandLine('python "a b.py"')).toEqual({ ok: true, argv: ['python', 'a b.py'] });
    expect(splitCommandLine('a | b').ok).toBe(false);
  });

  it('are imported without the generated command registry or a cycle', () => {
    expect(src('lib/shell.ts')).not.toMatch(/^import /m);
    for (const file of ['components/dashboard/triage/triageModel.ts', 'components/dashboard/incidents/transitionPreview.ts']) {
      expect(src(file)).not.toContain('commands/commandRegistry');
    }
    expect(src('components/dashboard/onboarding/captureCommand.ts')).not.toContain('commands/commandRegistry');
    expect(src('components/dashboard/commands/commandRegistry.ts')).not.toContain('onboarding/captureCommand');
  });
});
