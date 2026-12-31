/**
 * Signing in from a `nova serve` link: the single-use ticket leaves the address
 * bar and is exchanged for a cookie; the stored connection holds no token, and
 * requests carry the page header instead of `Authorization`.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api, followOtherTabs, replaceSignIn, setConnection } from '@/lib/api';
import { cookieSession } from '@/lib/bearer';
import { endBrowserSession, linkRefusal, NEW_LINK_COMMAND, signInFromUrl } from '@/lib/browserSession';
import { shareableUrl } from '@/lib/shareLink';
import { RESUME_KEY } from '@/lib/signOutMemory';

const BASE = 'http://127.0.0.1:4321';
const HELD = cookieSession('page-key-1');

interface Call { url: string; init: RequestInit | undefined }
let calls: Call[] = [];

function answer(status: number, body: unknown = { expires_in: 28800, page_key: 'page-key-1' }): void {
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url: String(url), init });
    return new Response(JSON.stringify(body), { status });
  }));
}

const header = (call: Call, name: string) => new Headers(call.init?.headers).get(name);

beforeEach(() => {
  calls = [];
  localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState({}, '', '/');
});

describe('signInFromUrl', () => {
  it('exchanges the ticket, strips it, and keeps the page key', async () => {
    window.history.replaceState({}, '', '/dashboard?ticket=one-time&tab=runs#x');
    answer(200);
    expect(await signInFromUrl(BASE)).toEqual({ kind: 'connected', token: HELD });
    expect(window.location.search + window.location.hash).toBe('?tab=runs#x');
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe(`${BASE}/api/session`);
    expect(calls[0].init?.method).toBe('POST');
    expect(calls[0].init?.body).toBe(JSON.stringify({ ticket: 'one-time' }));
    expect(header(calls[0], 'x-nova-session')).not.toBeNull();
    expect(header(calls[0], 'authorization')).toBeNull();
  });

  it('sends the key of a session it already holds, and only of a cookie session', async () => {
    for (const [held, sent] of [[HELD, 'page-key-1'], ['a-pasted-token', 'new'], ['', 'new']]) {
      calls = [];
      window.history.replaceState({}, '', '/dashboard?ticket=again');
      answer(200);
      await signInFromUrl(BASE, held);
      const opened = calls.find((call) => call.init?.method === 'POST')!;
      expect(header(opened, 'x-nova-session')).toBe(sent);
      expect(header(opened, 'authorization')).toBeNull();
    }
  });

  it.each([
    ['another token replaced a live sign-in', 200, 'page-key-2', true],
    ['the same sign-in goes on', 200, 'page-key-1', undefined],
    ['the held sign-in had already ended', 401, 'page-key-2', undefined],
  ])('says whether the sign-in changed: %s', async (_case, held, key, switched) => {
    window.history.replaceState({}, '', '/dashboard?ticket=t');
    vi.stubGlobal('fetch', vi.fn(async (url: string) => String(url).endsWith('/api/version')
      ? new Response('{}', { status: held })
      : new Response(JSON.stringify({ page_key: key }), { status: 200 })));
    expect(await signInFromUrl(BASE, HELD)).toEqual(
      { kind: 'connected', token: cookieSession(key), ...(switched ? { switched } : {}) });
  });

  it('reports a used or expired ticket, still stripped', async () => {
    window.history.replaceState({}, '', '/dashboard?ticket=used');
    answer(401, { detail: 'used' });
    expect(await signInFromUrl(BASE)).toEqual({ kind: 'refused' });
    expect(window.location.search).toBe('');
  });

  it('does not take a 200 without a page key for a session', async () => {
    window.history.replaceState({}, '', '/dashboard?ticket=t');
    answer(200, { expires_in: 28800 });
    expect(await signInFromUrl(BASE)).toEqual({ kind: 'refused' });
  });

  it('does not sign in with a token from the URL, only removes it', async () => {
    window.history.replaceState({}, '', '/dashboard?token=long-lived&tab=runs');
    answer(200);
    expect(await signInFromUrl(BASE)).toEqual({ kind: 'token-link' });
    expect(calls).toHaveLength(0);
    expect(window.location.search).toBe('?tab=runs');
    expect(localStorage.length).toBe(0);
  });

  it.each([
    ['access_token', '/dashboard?access_token=long-lived&tab=runs#x', '?tab=runs#x'],
    ['a name in capitals', '/dashboard?TOKEN=long-lived&tab=runs', '?tab=runs'],
    ['the fragment', '/dashboard?tab=runs#token=long-lived&view=1', '?tab=runs#view=1'],
  ])('removes a token written as %s from the address bar', async (_form, href, left) => {
    window.history.replaceState({}, '', href);
    answer(200);
    expect(await signInFromUrl(BASE)).toEqual({ kind: 'token-link' });
    expect(calls).toHaveLength(0);
    expect(window.location.search + window.location.hash).toBe(left);
  });

  it('removes an empty ticket without calling it a token', async () => {
    window.history.replaceState({}, '', '/dashboard?ticket=&tab=runs');
    answer(200);
    expect(await signInFromUrl(BASE)).toEqual({ kind: 'none' });
    expect(window.location.search).toBe('?tab=runs');
  });

  it('leaves an address without a credential as it is written', async () => {
    window.history.replaceState({}, '', '/dashboard?tab=runs&q=a%20b#trace');
    answer(200);
    expect(await signInFromUrl(BASE)).toEqual({ kind: 'none' });
    expect(window.location.search + window.location.hash).toBe('?tab=runs&q=a%20b#trace');
  });

  it('asks nothing when the URL carries no credential', async () => {
    window.history.replaceState({}, '', '/dashboard?tab=runs');
    answer(200);
    expect(await signInFromUrl(BASE)).toEqual({ kind: 'none' });
    expect(calls).toHaveLength(0);
  });
});

describe('a cookie connection', () => {
  it('sends the page key and no Authorization, never in the URL', async () => {
    setConnection(HELD, BASE);
    answer(200, { views: [] });
    await api.listSavedViews();
    expect(header(calls[0], 'x-nova-session')).toBe('page-key-1');
    expect(header(calls[0], 'authorization')).toBeNull();
    expect(calls[0].init?.credentials).toBe('same-origin');
    expect(calls[0].url).not.toContain('page-key-1');
  });

  it('is ended on the server at disconnect, with the page key', async () => {
    answer(200);
    await endBrowserSession(BASE, HELD);
    expect(calls[0].init?.method).toBe('DELETE');
    expect(calls[0].url).toBe(`${BASE}/api/session`);
    expect(header(calls[0], 'x-nova-session')).toBe('page-key-1');
  });
});

it('a link that did not sign in says how to get a new one', () => {
  expect(NEW_LINK_COMMAND).toBe('nova serve --new-link');
  expect(linkRefusal({ kind: 'refused' })).toMatch(/used or has expired.*nova serve --new-link/);
  expect(linkRefusal({ kind: 'token-link' })).toMatch(/no longer accepted.*nova serve --new-link/);
  expect(linkRefusal({ kind: 'none' })).toBeNull();
  expect(linkRefusal({ kind: 'connected', token: HELD })).toBeNull();
});

it('a share link drops a ticket', () => {
  expect(shareableUrl(`${BASE}/dashboard?ticket=t&tab=runs`)).toBe(`${BASE}/dashboard?tab=runs`);
});

describe('a sign-in with another token', () => {
  const changed = () => window.dispatchEvent(new StorageEvent('storage', {
    key: 'novafabric.sign-in-changed', newValue: '1', storageArea: localStorage,
  }));

  it('forgets the earlier work and keeps the new connection', () => {
    localStorage.setItem(RESUME_KEY, '[]');
    replaceSignIn(cookieSession('page-key-2'), BASE);
    expect(localStorage.getItem(RESUME_KEY)).toBeNull();
    expect(localStorage.getItem('novafabric.serve-token')).toBe(cookieSession('page-key-2'));
  });

  it('loads the other tabs again, and leaves one that holds its own token', () => {
    const reload = vi.fn();
    const unfollow = followOtherTabs(reload);
    setConnection(HELD, BASE);
    changed();
    expect(reload).toHaveBeenCalledTimes(1);
    setConnection('a-pasted-token', BASE);
    changed();
    expect(reload).toHaveBeenCalledTimes(1);
    unfollow();
  });
});
