/**
 * Serve-token handling for the topology viewer (#278).
 *
 * The main dashboard opens this app in a new tab as `/topology/?token=…`, because a
 * new tab cannot carry an `Authorization` header. The viewer reads the token from the
 * URL once, keeps it in memory only, and removes `token` / `access_token` from the
 * address bar with `history.replaceState`, so the token does not stay in the browser
 * history or travel with a copied link.
 *
 * Every HTTP request then goes through {@link authFetch}, which sends the token as
 * `Authorization: Bearer …` (the serve routes read that header before `?token=`).
 * Only the transports that cannot set a header keep the query token; their URL
 * builders live in `../api/endpoints.ts`.
 */

/** Query parameters that may carry the token on the way in; all are stripped. */
const TOKEN_PARAMS = ["token", "access_token"] as const;

export interface LocationLike {
  search: string;
  pathname: string;
  hash: string;
}

export interface HistoryLike {
  replaceState(data: unknown, unused: string, url?: string | null): void;
}

/**
 * Read the token from `loc` and remove every token parameter from the address bar.
 *
 * `token` wins over `access_token` when both are present. The address bar is cleaned
 * even when the parameter is empty, and other query parameters and the fragment are
 * kept. Returns `""` when the URL carries no token.
 */
export function consumeTokenFromUrl(loc: LocationLike, hist: HistoryLike): string {
  const params = new URLSearchParams(loc.search);
  let found = "";
  for (const name of TOKEN_PARAMS) {
    const value = params.get(name);
    if (!found && value) found = value;
  }
  if (TOKEN_PARAMS.some((name) => params.has(name))) {
    for (const name of TOKEN_PARAMS) params.delete(name);
    const qs = params.toString();
    try {
      hist.replaceState({}, "", `${loc.pathname}${qs ? `?${qs}` : ""}${loc.hash}`);
    } catch {
      // A history API that refuses the call must not stop the viewer from starting.
    }
  }
  return found;
}

let cachedToken: string | null = null;

/**
 * The serve token for this page load, read from the URL on the first call only.
 *
 * Later calls return the in-memory value: the URL no longer carries the token after
 * the first call, and React's StrictMode renders the root component twice.
 */
export function getServeToken(): string {
  if (cachedToken === null) {
    cachedToken =
      typeof window === "undefined" ? "" : consumeTokenFromUrl(window.location, window.history);
  }
  return cachedToken;
}

/** Forget the cached token. Tests only. */
export function resetServeTokenForTests(): void {
  cachedToken = null;
}

/** `init` with `Authorization: Bearer <token>` added; other headers are kept. */
export function withBearer(token: string, init: RequestInit = {}): RequestInit {
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  return { ...init, headers };
}

/** `fetch` with the serve token in the `Authorization` header, never in the URL. */
export function authFetch(token: string, url: string, init?: RequestInit): Promise<Response> {
  return fetch(url, withBearer(token, init));
}
