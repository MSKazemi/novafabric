/**
 * Signing in from a `nova serve` link.
 *
 * The link carries a single-use `?ticket=`. It is removed from the address bar
 * at once and exchanged (`POST /api/session`) for an HttpOnly, SameSite=Strict
 * cookie and a page key, so no token is in the link, in history or in this
 * origin's storage. A link that carries the token itself (`?token=`) is not
 * signed in with: the token is only removed from the address bar.
 */
import { cookieSession, isCookieSession, withBearer } from './bearer';

/** What the address bar held, and what became of it. */
export type LinkSignIn =
  /** No credential in the URL. */
  | { kind: 'none' }
  /** Signed in: store `token` as this origin's connection. */
  | { kind: 'connected'; token: string }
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

/** Take `ticket` and `token` out of the address bar; other parameters stay. */
function takeCredentials(): { ticket: string | null; hadToken: boolean } {
  const params = new URLSearchParams(window.location.search);
  const ticket = params.get('ticket');
  const hadToken = params.has('token');
  if (params.has('ticket') || hadToken) {
    params.delete('ticket');
    params.delete('token');
    const qs = params.toString();
    window.history.replaceState(
      {}, '', `${window.location.pathname}${qs ? `?${qs}` : ''}${window.location.hash}`,
    );
  }
  return { ticket, hadToken };
}

/** The page key of the session the ticket opened, or `null`. */
async function openSession(base: string, ticket: string, held: string): Promise<string | null> {
  try {
    const res = await fetch(`${base}/api/session`, withBearer(held, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ ticket }),
    }));
    if (!res.ok) return null;
    const body = (await res.json()) as { page_key?: unknown } | null;
    return typeof body?.page_key === 'string' && body.page_key ? body.page_key : null;
  } catch {
    return null;
  }
}

/**
 * `held` is this origin's stored connection. A cookie session's key is sent along,
 * so that the server replaces that session and other tabs stay signed in.
 */
export async function signInFromUrl(base: string, held = ''): Promise<LinkSignIn> {
  if (typeof window === 'undefined') return { kind: 'none' };
  const { ticket, hadToken } = takeCredentials();
  if (!ticket) return hadToken ? { kind: 'token-link' } : { kind: 'none' };
  const pageKey = await openSession(base, ticket, isCookieSession(held) ? held : OPENING);
  return pageKey ? { kind: 'connected', token: cookieSession(pageKey) } : { kind: 'refused' };
}

/** End the cookie session; a failure leaves the cookie to expire on its own. */
export async function endBrowserSession(base: string, token: string): Promise<void> {
  try {
    await fetch(`${base}/api/session`, withBearer(token, { method: 'DELETE' }));
  } catch {
    /* the server is not there; nothing to end it on */
  }
}
