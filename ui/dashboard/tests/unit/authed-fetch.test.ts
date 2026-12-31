/**
 * A view that reads the raw `Response` ends the session on a 401 like every method of
 * lib/api.ts: only when the server refuses the credential itself (`/api/version` too).
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { getConnection, setConnection } from '@/lib/api';
import { authedFetch } from '@/lib/authedFetch';
import { fetchExportKinds, runExport } from '@/components/dashboard/compliance/exportApi';

const TOKEN = 'tok-authed-fetch';
const BASE = 'http://127.0.0.1:4321';

/** Every route answers `route`; the probe (`/api/version`) answers `probe`. */
function serve(route: number, probe: number): string[] {
  const asked: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const path = new URL(String(url)).pathname;
    asked.push(path);
    const status = path === '/api/version' ? probe : route;
    return new Response(JSON.stringify({ detail: 'refused by the test', kinds: [], count: 0 }), { status });
  }));
  return asked;
}

beforeEach(() => { setConnection(TOKEN, BASE); });
afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  sessionStorage.clear();
});

const calls: Array<[string, () => Promise<unknown>]> = [
  ['the export kinds', () => fetchExportKinds()],
  ['an export', () => runExport('rocrate', { run_id: 'r1' })],
  ['the cost report', () => authedFetch('/api/cost/report?days=7')],
];

describe('a 401 outside lib/api.ts', () => {
  it.each(calls)('%s: ends the session when the credential is refused', async (_name, call) => {
    serve(401, 401);
    await expect(call()).rejects.toMatchObject({
      status: 401,
      message: expect.stringContaining('session expired'),
    });
    expect(getConnection().token).toBeFalsy();
  });

  it.each(calls)('%s: keeps the session when only the route refused', async (_name, call) => {
    serve(401, 200);
    await expect(call()).rejects.toMatchObject({
      status: 401,
      message: expect.stringContaining('still signed in'),
    });
    expect(getConnection().token).toBe(TOKEN);
  });

  it('leaves every other refusal to the caller, without a probe', async () => {
    const asked = serve(403, 401);
    expect((await authedFetch('/api/x')).status).toBe(403);
    await expect(fetchExportKinds()).rejects.toMatchObject({ status: 403, message: 'refused by the test' });
    expect(asked).not.toContain('/api/version');
    expect(getConnection().token).toBe(TOKEN);
  });

  it('asks nothing without a token', async () => {
    setConnection('', BASE);
    const asked = serve(200, 200);
    await expect(authedFetch('/api/x')).rejects.toMatchObject({ status: 401 });
    expect(asked).toEqual([]);
  });
});

/** Every request goes through one function, which warns about a lost audit record. */
const DIRECT = ['lib/sendRequest.ts'];
/** The files that may call `sendRequest()`; each one deals with a 401. */
const SENDERS = ['lib/api.ts', 'lib/authedFetch.ts', 'lib/browserSession.ts', 'lib/sendRequest.ts'];
/** `fetch(` that is not a method (`src.fetch(`, `async fetch(`) or part of a longer name. */
const FETCH_CALL = /(?<![.\w]|async )(?:(?:window|globalThis|self)\.)?fetch\(/;
const SEND_CALL = /(?<![.\w])sendRequest\(/;

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) return sources(full);
    return /\.(ts|tsx|astro)$/.test(name) ? [full] : [];
  });
}

describe('source scan', () => {
  it.each([
    ['fetch(url)', true],
    ['window.fetch(url)', true],
    ['return fetch(`${base}/x`)', true],
    ['src.fetch(null)', false],
    ['authedFetch(url)', false],
    ['prefetch(url)', false],
    ['async fetch(type) {}', false],
  ])('reads %s as a direct call: %s', (code, direct) => {
    expect(FETCH_CALL.test(code)).toBe(direct);
  });

  const root = join(__dirname, '../../src');
  const calling = (call: RegExp) => sources(root)
    .filter((file) => call.test(
      readFileSync(file, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, ''),
    ))
    .map((file) => relative(root, file).split(sep).join('/'))
    .sort();

  it('finds no other direct fetch()', () => {
    expect(calling(FETCH_CALL), 'use authedFetch() from lib/authedFetch.ts').toEqual(DIRECT);
  });

  it('finds no other sender', () => {
    expect(calling(SEND_CALL), 'use authedFetch() from lib/authedFetch.ts').toEqual(SENDERS);
  });
});
