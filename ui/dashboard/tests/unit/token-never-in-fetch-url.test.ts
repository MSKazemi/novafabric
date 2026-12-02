/**
 * #278 — the dashboard token never rides in the URL of a `fetch()`.
 *
 * A URL ends up in browser history, the network panel, proxy and server
 * request logs; a header does not. Every `nova serve` HTTP route reads
 * `Authorization: Bearer` first, so `fetch()` sends the token there.
 *
 * Two layers:
 *   1. behaviour — each request helper (GET, POST, DELETE, cart export, blob
 *      export, reports, the compliance-export client, token validation) is
 *      called with `fetch` stubbed, and every URL it built is checked;
 *   2. source — a scan of `src/` for code that writes a token into a URL, with
 *      an exact allowlist of the transports that cannot set a header
 *      (`EventSource`, a download link, a new tab on another page).
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api, setConnection, validateToken } from '@/lib/api';
import { queryString, withBearer } from '@/lib/bearer';
import { fetchExportKinds, runExport } from '@/components/dashboard/compliance/exportApi';

const TOKEN = 'tok-SECRET-278';
const BASE = 'http://127.0.0.1:4321';

interface Call { url: string; init: RequestInit | undefined }
let calls: Call[] = [];

beforeEach(() => {
  calls = [];
  setConnection(TOKEN, BASE);
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), init });
      return new Response(JSON.stringify({ ok: true, kinds: [], count: 0, views: [] }), { status: 200 });
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

function expectHeaderNotUrl(call: Call): void {
  const url = new URL(call.url);
  expect(call.url).not.toContain(TOKEN);
  expect(url.searchParams.has('token')).toBe(false);
  expect(url.searchParams.has('access_token')).toBe(false);
  expect(new Headers(call.init?.headers).get('authorization')).toBe(`Bearer ${TOKEN}`);
}

describe('withBearer / queryString', () => {
  it('sets the Authorization header and keeps the caller headers and method', () => {
    const init = withBearer('t', { method: 'POST', headers: { 'content-type': 'application/json' } });
    const h = new Headers(init.headers);
    expect(h.get('authorization')).toBe('Bearer t');
    expect(h.get('content-type')).toBe('application/json');
    expect(init.method).toBe('POST');
  });

  it('gives no dangling separator for an empty query', () => {
    expect(queryString(new URLSearchParams())).toBe('');
    expect(queryString(new URLSearchParams({ a: '1' }))).toBe('?a=1');
    expect(queryString(new URLSearchParams({ a: '1' }), '&')).toBe('&a=1');
  });
});

describe('every non-streaming request sends the token as a header, never in the URL', () => {
  const cases: Array<[string, () => Promise<unknown>]> = [
    ['GET request()', () => api.listSavedViews()],
    ['GET request() with its own query', () => api.getRunSafetyCase('run-1', 'clymer-generic-v0')],
    ['POST postJson()', () => api.saveView('v', {} as never)],
    ['DELETE deleteRequest()', () => api.deleteView('v1')],
    ['DELETE deleteRequest() with a query', () => api.deleteRun('run-1', true)],
    ['POST evidence-cart export', () => api.exportEvidenceCart([])],
    ['blob export', () => api.exportDashboardDocument('dashboard', 'd1')],
    ['report (json)', () => api.reports.fetch('run-history', { days: '7' }, 'json')],
    ['report export (html)', () => api.reports.export('run-history', {}, 'html')],
    ['compliance export kinds', () => fetchExportKinds()],
    ['compliance export run', () => runExport('rocrate', { run_id: 'r' })],
    ['connect-time token validation', () => validateToken(BASE, TOKEN)],
  ];

  it.each(cases)('%s', async (_name, call) => {
    await call();
    expect(calls.length).toBeGreaterThan(0);
    for (const c of calls) expectHeaderNotUrl(c);
  });

  it('keeps the other query parameters and drops only the token', async () => {
    await api.deleteRun('run-1', true);
    const url = new URL(calls[0].url);
    expect(url.searchParams.get('force')).toBe('true');
    await api.reports.fetch('run-history', { days: '7' }, 'csv');
    const report = new URL(calls[1].url);
    expect(report.searchParams.get('format')).toBe('csv');
    expect(report.searchParams.get('days')).toBe('7');
  });

  it('keeps the JSON content type on a POST', async () => {
    await api.saveView('v', {} as never);
    expect(new Headers(calls[0].init?.headers).get('content-type')).toBe('application/json');
    expect(calls[0].init?.method).toBe('POST');
  });
});

// ---------------------------------------------------------------------------
// Source scan
// ---------------------------------------------------------------------------

const SRC = join(__dirname, '../../src');

/**
 * Code that writes a token into a URL. Matched against the whole file (comments
 * stripped), not line by line, so a params object or call split over several
 * lines is caught too:
 *   - `?token=${…}`, `&token=${…}`, `` `token=${…}` ``, `'token=' + …`
 *   - `new URLSearchParams({ …, token, … })` / `{ token: … }` (any layout)
 *   - `.set('token', …)` / `.append("token", …)` (any layout)
 */
const TOKEN_IN_URL: RegExp[] = [
  /\btoken=(?:\$\{|['"`]\s*\+)/g,
  /URLSearchParams\(\s*\{[^}]*?\btoken\b[^}]*\}/g,
  /\.(?:set|append)\(\s*['"`]token['"`]/g,
];

/** Block comments and whole-line `//` comments removed, newlines kept (line numbers stay right). */
function stripComments(text: string): string {
  return text
    .replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, ' '))
    .replace(/^\s*\/\/.*$/gm, '');
}

/** Every token-in-URL site in `text`, as `line: snippet`. */
function tokenInUrlSites(text: string): string[] {
  const code = stripComments(text);
  const sites: Array<[number, string]> = [];
  for (const re of TOKEN_IN_URL) {
    for (const m of code.matchAll(re)) {
      const line = code.slice(0, m.index).split('\n').length;
      sites.push([line, m[0].replace(/\s+/g, ' ').slice(0, 80)]);
    }
  }
  return sites.sort((a, b) => a[0] - b[0]).map(([line, snip]) => `${line}: ${snip}`);
}

/**
 * The only places a token may still go into a URL, each a transport that cannot
 * carry a header. Exact counts: a new site fails, and so does a removed one
 * (shrink the list when a transport moves to a header).
 */
const ALLOWED: Record<string, { count: number; why: string }> = {
  'lib/api.ts': { count: 2, why: 'EventSource for /api/runs/stream (plain and managed reconnecting stream)' },
  'components/evidence/EvidenceList.tsx': { count: 1, why: 'download link the browser follows' },
  'components/evidence/EvidenceDetail.tsx': { count: 1, why: 'download link the browser follows' },
  'components/dashboard/TopologyLauncher.tsx': { count: 1, why: 'new tab on the separate /topology/ viewer' },
};

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) out.push(...sourceFiles(full));
    else if (/\.(ts|tsx|astro)$/.test(name) && !/\.test\.tsx?$/.test(name)) out.push(full);
  }
  return out;
}

describe('the scan itself catches the shapes it must', () => {
  // The request() helper as it stood before #278: the token on its own line of a
  // multi-line params object. A line-based scan missed it.
  const OLD_REQUEST = `
async function request<T>(path: string, query: Record<string, unknown> = {}): Promise<T> {
  const { token, base } = getCfg();
  const params = new URLSearchParams({
    token,
    ...Object.fromEntries(
      Object.entries(query)
        .filter(([, v]) => v !== undefined && v !== null)
        .map(([k, v]) => [k, String(v)]),
    ),
  });
  const res = await fetch(\`\${base}\${path}?\${params.toString()}\`);
}`;

  it('flags the multi-line params object of the old request() helper', () => {
    expect(tokenInUrlSites(OLD_REQUEST)).toEqual([expect.stringMatching(/^4: URLSearchParams\(\{ token,/)]);
  });

  it.each([
    ['template literal', 'fetch(`${base}/api/x?a=1&token=${encodeURIComponent(t)}`)'],
    ['template literal split over lines', 'const u = `${base}/api/x?a=1\n  &token=${t}`;'],
    ['string concatenation', "const u = base + '/api/x?token=' + t;"],
    ['params object with a key', 'new URLSearchParams({ format,\n  token: t })'],
    ['setter split over lines', "sp.set(\n  'token',\n  t)"],
    ['append', 'sp.append("token", t)'],
  ])('flags a %s', (_name, code) => {
    expect(tokenInUrlSites(code)).toHaveLength(1);
  });

  it.each([
    ['the header helper', 'fetch(url, withBearer(token))'],
    ['a params object without the token', 'new URLSearchParams({ format })\nconst token = 1;'],
    ['a comment', '// sends ?token=${t} on the stream\n/* sp.set("token", t) */'],
    ['access_token in prose', 'const s = `access_token=${x}`;'],
  ])('does not flag %s', (_name, code) => {
    expect(tokenInUrlSites(code)).toEqual([]);
  });
});

describe('source scan: no new token-in-URL site', () => {
  const hits: Record<string, string[]> = {};
  for (const file of sourceFiles(SRC)) {
    const rel = relative(SRC, file).split(sep).join('/');
    const sites = tokenInUrlSites(readFileSync(file, 'utf8'));
    if (sites.length) hits[rel] = sites;
  }

  it('scans the dashboard source, .astro pages included (the glob is not empty)', () => {
    const files = sourceFiles(SRC);
    expect(files.length).toBeGreaterThan(50);
    expect(files.some((f) => f.endsWith('.astro'))).toBe(true);
  });

  it('puts a token into a URL only where no header can be sent', () => {
    const unexpected = Object.entries(hits)
      .filter(([rel]) => !(rel in ALLOWED))
      .map(([rel, lines]) => `${rel}\n  ${lines.join('\n  ')}`);
    expect(unexpected, 'use withBearer() from lib/bearer.ts instead of ?token=').toEqual([]);
  });

  it.each(Object.entries(ALLOWED))('%s keeps exactly its allowed count', (rel, { count }) => {
    expect(hits[rel] ?? []).toHaveLength(count);
  });
});
