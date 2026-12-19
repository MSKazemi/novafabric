/**
 * The dashboard token goes in an `Authorization: Bearer` header, never in the
 * URL of a `fetch()` (issue #278).
 *
 * A URL is copied into places a header is not: browser history, the network
 * panel's "copy as URL", proxy and server request logs, error reports. Every
 * `nova serve` HTTP route reads the header first (`verify_token` and the scope
 * check in `serve/authz.py`), so a request the dashboard makes with `fetch()`
 * never needs `?token=`.
 *
 * Where a header cannot be set, the token still stays out of the URL: the run
 * stream's `EventSource` carries a single-use ticket (`mintRunStreamTicket` in
 * `api.ts`), downloads are fetched and saved by script (`evidenceDownload.ts`),
 * and a `/topology/` tab on another origin asks for the token by message
 * (`TopologyLauncher.tsx`).
 * `tests/unit/token-never-in-fetch-url.test.ts` pins that no site remains.
 *
 * A dashboard opened from a `nova serve` link holds no token at all: the server
 * gave it an HttpOnly cookie and a page key (`browserSession.ts`), and the stored
 * connection holds {@link cookieSession} of that key in the token's place. The
 * cookie does nothing without the key: cookies are not separated by port, and
 * this origin's storage is.
 */

/** Starts a stored "token" that means "signed in by cookie". No server token holds an `@`. */
export const COOKIE_SESSION = '@cookie:';

export function cookieSession(pageKey: string): string {
  return `${COOKIE_SESSION}${pageKey}`;
}

export function isCookieSession(token: string): boolean {
  return token.startsWith(COOKIE_SESSION);
}

/** Carries the page key; the server counts the cookie only together with it. */
export const SESSION_HEADER = 'X-Nova-Session';

/** Kept apart from `api.ts` so a test that mocks `@/lib/api` still gets the real helper. */
export function withBearer(token: string, init: RequestInit = {}): RequestInit {
  const headers = new Headers(init.headers);
  if (isCookieSession(token)) {
    headers.set(SESSION_HEADER, token.slice(COOKIE_SESSION.length));
    return { ...init, headers, credentials: 'same-origin' };
  }
  headers.set('Authorization', `Bearer ${token}`);
  return { ...init, headers };
}

/** `?a=b` for a non-empty query, `''` otherwise — no dangling `?` once the token is gone. */
export function queryString(params: URLSearchParams, joiner: '?' | '&' = '?'): string {
  const qs = params.toString();
  return qs ? `${joiner}${qs}` : '';
}
