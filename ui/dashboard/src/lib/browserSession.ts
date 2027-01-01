/**
 * Signing in from a `nova serve` link.
 *
 * The link carries a single-use `?ticket=`. It is removed from the address bar
 * at once and exchanged (`POST /api/session`) for an HttpOnly, SameSite=Strict
 * cookie and a page key, so no token is in the link, in history or in this
 * origin's storage. A link that carries the token itself (`?token=`) is not
 * signed in with: the token is only removed from the address bar.
 *
 * A token pasted into the connect form is exchanged the same way
 * ({@link signInWithToken}), so that it is not stored either.
 */
import { sendRequest } from './sendRequest';
import { COOKIE_SESSION, cookieSession, isCookieSession, SESSION_HEADER, withBearer } from './bearer';
import { CREDENTIAL_PARAMS, shareableHash, shareableSearch } from './shareLink';

/** What the address bar held, and what became of it. */
export type LinkSignIn =
  /** No credential in the URL. */
  | { kind: 'none' }
  /**
   * Signed in: store `token` as this origin's connection. `switched`: the link ended a
   * sign-in that was still live and carried another token.
   */
  | { kind: 'connected'; token: string; switched?: true }
  /** The ticket was used, expired or unknown (or the server did not answer). */
  | { kind: 'refused' }
  /** A `?token=` link: not accepted. */
  | { kind: 'token-link' };

/** Prints a new link for the running server; a link works once. */
export const NEW_LINK_COMMAND = 'nova serve --new-link';

/** Why the link in the address bar did not sign in, or `null` when there is nothing to say. */
export function linkRefusal(link: LinkSignIn): string | null {
  const next = `Run \`${NEW_LINK_COMMAND}\` for a new link, or paste the token: `
    + 'cat "${NOVAFABRIC_HOME:-$HOME/.novafabric}/.serve-token"';
  if (link.kind === 'refused') return `This link has already been used or has expired. ${next}`;
  if (link.kind === 'token-link') return `A link that carries the token is no longer accepted. ${next}`;
  return null;
}

/** Sent while opening a session, when there is no page key yet. */
const OPENING = cookieSession('new');

/** How long the exchange of a token may take before the token is only held. */
export const SESSION_DEADLINE_MS = 10_000;

/** The longest a sign-in waits for a sign-out this page sent and has no answer to. */
export const SIGN_OUT_WAIT_MS = 5_000;

/** The sign-outs this page has sent, or `null` when it has sent none. */
let signOuts: Promise<unknown> | null = null;

/**
 * The answer to a sign-out removes the session cookie, and a browser may hold it back
 * while it empties its cache. A session opened meanwhile would lose its cookie when it
 * arrives. Bounded, so that a slow answer keeps nobody out.
 */
async function afterSignOut(): Promise<void> {
  if (!signOuts) return;
  let timer: ReturnType<typeof setTimeout> | undefined;
  await Promise.race([signOuts, new Promise((done) => { timer = setTimeout(done, SIGN_OUT_WAIT_MS); })]);
  clearTimeout(timer);
}

/**
 * Take every credential out of the address bar, in the query and the fragment, under
 * each name a share link drops (`CREDENTIAL_PARAMS`); the rest of the address stays.
 */
function takeCredentials(): { ticket: string | null; hadToken: boolean } {
  const { pathname, search, hash } = window.location;
  const ticket = new URLSearchParams(search).get('ticket');
  const cleanSearch = shareableSearch(search);
  const cleanHash = shareableHash(hash);
  const removed = cleanSearch !== search || cleanHash !== hash;
  if (removed) window.history.replaceState({}, '', `${pathname}${cleanSearch}${cleanHash}`);
  const names = [search, hash.slice(1)].flatMap((part) => [...new URLSearchParams(part).keys()]);
  const hadToken = removed
    && names.some((name) => name !== 'ticket' && CREDENTIAL_PARAMS.includes(name.toLowerCase()));
  return { ticket, hadToken };
}

/** The page key of the session `init` opened, or `null`. */
async function openSession(base: string, init: RequestInit): Promise<string | null> {
  try {
    const res = await sendRequest(`${base}/api/session`, init);
    if (!res.ok) return null;
    const body = (await res.json()) as { page_key?: unknown } | null;
    return typeof body?.page_key === 'string' && body.page_key ? body.page_key : null;
  } catch {
    return null;
  }
}

const JSON_BODY = { 'content-type': 'application/json' };

/** Whether the server still accepts the stored session; no answer reads as no. */
async function stillSignedIn(base: string, held: string): Promise<boolean> {
  try {
    return (await sendRequest(`${base}/api/version`, withBearer(held, {}))).ok;
  } catch {
    return false;
  }
}

/**
 * `held` is this origin's stored connection. A cookie session's key is sent along,
 * so that the server replaces that session and other tabs stay signed in.
 *
 * The server keeps the key when the link carries the same token and makes a new one
 * when it carries another, so a new key for a session that was live means that the
 * sign-in changed. A session that had already ended says nothing about who is here.
 */
export async function signInFromUrl(base: string, held = ''): Promise<LinkSignIn> {
  if (typeof window === 'undefined') return { kind: 'none' };
  const { ticket, hadToken } = takeCredentials();
  if (!ticket) return hadToken ? { kind: 'token-link' } : { kind: 'none' };
  const live = isCookieSession(held) && await stillSignedIn(base, held);
  const pageKey = await openSession(base, withBearer(isCookieSession(held) ? held : OPENING, {
    method: 'POST',
    headers: JSON_BODY,
    body: JSON.stringify({ ticket }),
  }));
  if (!pageKey) return { kind: 'refused' };
  const token = cookieSession(pageKey);
  return live && token !== held ? { kind: 'connected', token, switched: true } : { kind: 'connected', token };
}

/** A cookie session works only with the server that serves this page. */
function isOwnOrigin(base: string): boolean {
  try {
    return new URL(base, window.location.href).origin === window.location.origin;
  } catch {
    return false;
  }
}

/**
 * What to keep of a token: the page key of a cookie session opened with it, or,
 * where there can be none (a server on another origin, or one that did not open
 * it), the token itself, which `setConnection` holds in memory and never stores.
 * `held` is this origin's stored connection, as for {@link signInFromUrl}.
 */
export async function signInWithToken(base: string, token: string, held = ''): Promise<string> {
  if (!isOwnOrigin(base)) return token;
  await afterSignOut();
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), SESSION_DEADLINE_MS);
  try {
    const key = (isCookieSession(held) ? held : OPENING).slice(COOKIE_SESSION.length);
    const pageKey = await openSession(base, withBearer(token, {
      method: 'POST',
      headers: { ...JSON_BODY, [SESSION_HEADER]: key },
      body: '{}',
      signal: abort.signal,
    }));
    return pageKey ? cookieSession(pageKey) : token;
  } finally {
    clearTimeout(timer);
  }
}

/** End the cookie session; a failure leaves the cookie to expire on its own. */
export function endBrowserSession(base: string, token: string): Promise<void> {
  const ended = sendSignOut(base, token);
  signOuts = Promise.all([signOuts, ended]);
  return ended;
}

async function sendSignOut(base: string, token: string): Promise<void> {
  try {
    await sendRequest(`${base}/api/session`, withBearer(token, { method: 'DELETE' }));
  } catch {
    /* the server is not there; nothing to end it on */
  }
}
