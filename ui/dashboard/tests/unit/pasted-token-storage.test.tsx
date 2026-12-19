/**
 * A pasted token is never written to the browser's storage.
 *
 * The connect form exchanges it (`POST /api/session`) for the cookie session and
 * keeps the page key only. Where there can be no cookie session (a server on
 * another origin, or one that did not open it) the token is held in memory, for
 * this page. A token an earlier version stored is removed at start.
 */
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import ConnectPanel from '@/components/dashboard/ConnectPanel';
import DashboardApp from '@/components/dashboard/DashboardApp';
import { api, BASE_KEY, clearConnection, getConnection, setConnection, TOKEN_KEY } from '@/lib/api';
import { cookieSession } from '@/lib/bearer';

const TOKEN = 'pasted-admin-token-SECRET';
const OWN = window.location.origin;
const OTHER = 'http://127.0.0.1:9100';

interface Call { url: URL; init: RequestInit | undefined }
let calls: Call[] = [];
let written: string[] = [];

function serve(session: () => Response | Promise<Response>) {
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const parsed = new URL(url, OWN);
    calls.push({ url: parsed, init });
    if (parsed.pathname === '/api/session') return session();
    return new Response(JSON.stringify({ ok: true, version: '0.0.0' }), { status: 200 });
  }));
}

const opened = () => new Response(JSON.stringify({ expires_in: 28800, page_key: 'key-1' }), { status: 200 });
const header = (call: Call, name: string) => new Headers(call.init?.headers).get(name);
const sessionCalls = () => calls.filter((c) => c.url.pathname === '/api/session');

/** Everything in either store, and everything ever written to one. */
function stored(): string {
  const now = [localStorage, sessionStorage].flatMap((store) =>
    Array.from({ length: store.length }, (_, i) => store.getItem(store.key(i) ?? '') ?? ''));
  return [...now, ...written].join('\n');
}

function watchWrites() {
  const setItem = Storage.prototype.setItem;
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key, value) {
    written.push(String(value));
    setItem.call(this, key, value);
  });
}

function submit(base: string) {
  fireEvent.change(screen.getByLabelText('Server URL'), { target: { value: base } });
  fireEvent.change(screen.getByPlaceholderText('paste token from terminal'), { target: { value: TOKEN } });
  fireEvent.click(screen.getByRole('button', { name: 'Connect →' }));
}

async function connectByForm(base: string) {
  const onConnected = vi.fn();
  render(<ConnectPanel bootError={null} setBootError={vi.fn()} onConnected={onConnected} />);
  submit(base);
  await waitFor(() => expect(onConnected).toHaveBeenCalled());
}

beforeEach(() => {
  calls = [];
  written = [];
  clearConnection();
  localStorage.clear();
  sessionStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('the connect form', () => {
  it('exchanges the token for a cookie session and stores the page key only', async () => {
    watchWrites();
    serve(opened);
    await connectByForm(OWN);

    const [call] = sessionCalls();
    expect(call.init?.method).toBe('POST');
    expect(header(call, 'authorization')).toBe(`Bearer ${TOKEN}`);
    expect(header(call, 'x-nova-session')).toBe('new');
    expect(call.url.href).not.toContain(TOKEN);
    expect(localStorage.getItem(TOKEN_KEY)).toBe(cookieSession('key-1'));
    expect(stored()).not.toContain(TOKEN);
  });

  it('sends the key of the session it replaces', async () => {
    setConnection(cookieSession('old-key'), OWN);
    serve(opened);
    await connectByForm(OWN);
    expect(header(sessionCalls()[0], 'x-nova-session')).toBe('old-key');
  });

  it('holds the token in memory for a server on another origin', async () => {
    watchWrites();
    serve(opened);
    await connectByForm(OTHER);

    expect(sessionCalls()).toHaveLength(0);
    expect(localStorage.getItem(TOKEN_KEY)).toBeNull();
    expect(stored()).not.toContain(TOKEN);
    expect(getConnection()).toEqual({ token: TOKEN, base: OTHER });
  });

  it.each([
    ['refuses it', () => new Response('{}', { status: 403 })],
    ['has no such route', () => new Response('{}', { status: 404 })],
    ['does not answer', () => Promise.reject(new TypeError('Failed to fetch'))],
  ])('holds the token in memory when the server %s', async (_what, session) => {
    watchWrites();
    serve(session);
    await connectByForm(OWN);

    expect(stored()).not.toContain(TOKEN);
    expect(getConnection().token).toBe(TOKEN);
    await api.listSavedViews();
    expect(header(calls[calls.length - 1], 'authorization')).toBe(`Bearer ${TOKEN}`);
  });
});

describe('a token an earlier version stored', () => {
  function store(base = OWN) {
    localStorage.setItem(TOKEN_KEY, TOKEN);
    localStorage.setItem(BASE_KEY, base);
  }

  it('is replaced by a cookie session at start', async () => {
    store();
    serve(opened);
    render(<DashboardApp />);
    await screen.findByText('connected');

    expect(header(sessionCalls()[0], 'authorization')).toBe(`Bearer ${TOKEN}`);
    expect(localStorage.getItem(TOKEN_KEY)).toBe(cookieSession('key-1'));
    expect(stored()).not.toContain(TOKEN);
  });

  it('is removed even when the server cannot be reached', async () => {
    store();
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
    render(<DashboardApp />);
    await screen.findByText(/Could not reach the server.*connect again/);

    expect(localStorage.getItem(TOKEN_KEY)).toBeNull();
    expect(stored()).not.toContain(TOKEN);
  });

  it('is forgotten when the connection is cleared in another tab', () => {
    setConnection(TOKEN, OTHER);
    localStorage.clear();
    expect(getConnection().token).toBeNull();
  });

  it('is removed by the first read, whoever makes it', () => {
    store(OTHER);
    expect(getConnection()).toEqual({ token: TOKEN, base: OTHER });
    expect(localStorage.getItem(TOKEN_KEY)).toBeNull();
    clearConnection();
    expect(getConnection().token).toBeNull();
  });
});

describe('the stored connection', () => {
  it('never takes a token, and disconnecting forgets the one held', () => {
    watchWrites();
    setConnection(TOKEN, `${OTHER}/`);
    expect(stored()).not.toContain(TOKEN);
    expect(getConnection()).toEqual({ token: TOKEN, base: OTHER });
    clearConnection();
    expect(getConnection().token).toBeNull();
  });
});
