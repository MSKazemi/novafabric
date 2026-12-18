/**
 * Serve-token handling for the topology viewer (#278).
 *
 * Where the token comes from, first match wins:
 *
 * 1. **The URL** (`?token=` / `?access_token=`): the link `nova serve` prints. The token
 *    is read once and removed from the address bar with `history.replaceState`, so it
 *    does not stay in the browser history or travel with a copied link; it is then kept
 *    in this tab's `sessionStorage`, so a reload keeps working.
 * 2. **The window that opened this one** ({@link acquireServeToken}): a dashboard served
 *    on another origin (it is connected to another server than the one serving it)
 *    cannot put the token in a new tab's headers, and does not put it in the URL. This
 *    page asks and the dashboard answers with `postMessage` to this origin only. The
 *    answer is taken only from the opener and only from a dashboard origin
 *    ({@link DASHBOARD_ORIGINS}, or this page's own), so another page that opens this
 *    one cannot plant a token. It is kept in memory only: a reload asks again, and the
 *    link to the opener is kept for that.
 * 3. **This tab's `sessionStorage`** copy of a token from the URL.
 * 4. **The dashboard's stored connection**: when the viewer is served on the same
 *    origin as the dashboard (the bundled case: `nova serve` serves `/topology/`), it
 *    reads the dashboard's own `localStorage` entry. The entry is used only when the
 *    server it was saved for is this page's origin, so a token for another server is
 *    never sent here.
 *
 * Every HTTP request then goes through {@link authFetch}, which sends the token as
 * `Authorization: Bearer …` (the serve routes read that header before `?token=`).
 * A `401` answer rejects the token for the rest of the page load (see
 * {@link rejectServeToken}): the tab's `sessionStorage` copy is removed, the viewer
 * stops, and the token is not offered again.
 * Only the transports that cannot set a header keep the query token; their URL
 * builders live in `../api/endpoints.ts`.
 */

/**
 * The dashboard's connection entry in `localStorage` (`ui/dashboard/src/lib/api.ts`,
 * `TOKEN_KEY` / `BASE_KEY`). Both apps read the same keys; a test on each side pins them.
 */
export const DASHBOARD_TOKEN_KEY = "novafabric.serve-token";
export const DASHBOARD_BASE_KEY = "novafabric.serve-base";
/** The server the dashboard talks to when it stored no base (its own default). */
export const DASHBOARD_DEFAULT_BASE = "http://127.0.0.1:4321";
/** This tab's copy of a token handed over in the URL, so a reload keeps it. */
export const SESSION_TOKEN_KEY = "novafabric.topology-token";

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

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

/** The origin of `url`, or `null` when it is not an absolute URL. */
function originOf(url: string): string | null {
  try {
    return new URL(url).origin;
  } catch {
    return null;
  }
}

/**
 * The dashboard's stored token, if it was saved for a server at `origin`.
 *
 * The dashboard keeps one connection (token + server base URL). Its token is used here
 * only when that base is this page's origin; an empty base means "this origin", as in
 * the dashboard's launcher, and a missing base means the dashboard's default. Blocked
 * storage gives `""`.
 */
export function dashboardTokenFor(origin: string, store: StorageLike | null): string {
  if (!store) return "";
  try {
    const token = store.getItem(DASHBOARD_TOKEN_KEY);
    if (!token) return "";
    const base = store.getItem(DASHBOARD_BASE_KEY) ?? DASHBOARD_DEFAULT_BASE;
    const target = base ? originOf(base) : origin;
    return target === origin ? token : "";
  } catch {
    return "";
  }
}

export interface TokenSources {
  location: LocationLike & { origin: string };
  history: HistoryLike;
  local: StorageLike | null;
  session: StorageLike | null;
}

/**
 * Resolve the serve token: the URL hand-off (stripped, then kept in `sessionStorage`),
 * else this tab's `sessionStorage` copy, else the dashboard's same-origin entry.
 * Returns `""` when there is none. Storage that throws is treated as empty.
 */
export function resolveServeToken(src: TokenSources): string {
  const fromUrl = consumeTokenFromUrl(src.location, src.history);
  if (fromUrl) {
    try {
      src.session?.setItem(SESSION_TOKEN_KEY, fromUrl);
    } catch {
      // Blocked storage: the token still works for this page load.
    }
    return fromUrl;
  }
  let fromSession = "";
  try {
    fromSession = src.session?.getItem(SESSION_TOKEN_KEY) ?? "";
  } catch {
    // Blocked storage: fall through to the dashboard's entry.
  }
  return fromSession || dashboardTokenFor(src.location.origin, src.local);
}

/** `window[name]`, or `null` when the browser refuses access (blocked storage). */
function storage(name: "localStorage" | "sessionStorage"): StorageLike | null {
  try {
    return window[name];
  } catch {
    return null;
  }
}

let cachedToken: string | null = null;

/**
 * The serve token for this page load (see {@link resolveServeToken}), resolved on the
 * first call only.
 *
 * Later calls return the in-memory value: the URL no longer carries the token after
 * the first call, and React's StrictMode renders the root component twice.
 */
export function getServeToken(): string {
  if (cachedToken === null) {
    cachedToken =
      typeof window === "undefined"
        ? ""
        : resolveServeToken({
            location: window.location,
            history: window.history,
            local: storage("localStorage"),
            session: storage("sessionStorage"),
          });
  }
  return cachedToken;
}

/** The messages of the hand-off; the dashboard's launcher declares the same two. */
export const TOPOLOGY_READY = "novafabric:topology-ready";
export const TOPOLOGY_TOKEN = "novafabric:topology-token";
/**
 * The origins a dashboard on another origin than this page can be served from: the
 * CORS list of `nova serve` (`serve/app.py`; a test there pins the two together).
 * A dashboard anywhere else cannot connect to this server, so it has no token to
 * give. Fixed here so that nothing the opening window controls can widen it.
 */
export const DASHBOARD_ORIGINS: readonly string[] = [
  "http://localhost:4321",
  "http://127.0.0.1:4321",
  "http://localhost:4322",
  "http://127.0.0.1:4322",
];
/** How long to wait for the opener before going on without it. */
export const OPENER_WAIT_MS = 3000;

/** What {@link acquireServeToken} needs from `window`. */
export interface ViewerWindow {
  opener: unknown;
  location: { search: string; origin: string };
  addEventListener(type: "message", fn: (e: MessageEvent) => void): void;
  removeEventListener(type: "message", fn: (e: MessageEvent) => void): void;
}

/** Ask `opener` for the token; `""` when no dashboard answers within `waitMs`. */
function askOpener(win: ViewerWindow, opener: Window, waitMs: number): Promise<string> {
  return new Promise((resolve) => {
    let timer: ReturnType<typeof setTimeout> | undefined = undefined;
    const done = (token: string) => {
      clearTimeout(timer);
      win.removeEventListener("message", onMessage);
      resolve(token);
    };
    function onMessage(e: MessageEvent) {
      if (e.source !== opener) return; // only the window that opened this one
      // ... and only while it shows a dashboard: any page can open this one.
      if (e.origin !== win.location.origin && !DASHBOARD_ORIGINS.includes(e.origin)) return;
      const data = e.data as { type?: unknown; token?: unknown } | null;
      if (data?.type !== TOPOLOGY_TOKEN || typeof data.token !== "string" || !data.token) return;
      done(data.token);
    }
    win.addEventListener("message", onMessage);
    timer = setTimeout(() => done(""), waitMs);
    // The request carries no secret, and this page cannot know which dashboard
    // origin the opener has; the answer's origin is what is checked.
    opener.postMessage({ type: TOPOLOGY_READY }, "*");
  });
}

/**
 * Resolve the token before the first render: ask the opener when there is one and the
 * URL carries no token, then fall back to {@link getServeToken}. A token from the
 * opener is held in memory only.
 */
export async function acquireServeToken(
  win: ViewerWindow = window,
  waitMs: number = OPENER_WAIT_MS,
): Promise<string> {
  const params = new URLSearchParams(win.location.search);
  const opener = win.opener as Window | null;
  if (opener && !TOKEN_PARAMS.some((name) => params.get(name))) {
    const token = await askOpener(win, opener, waitMs);
    if (token) {
      cachedToken = token;
      return token;
    }
  }
  return getServeToken();
}

type RejectListener = (token: string) => void;
const rejectListeners = new Set<RejectListener>();
const rejectedTokens = new Set<string>();

/** Whether the server has refused `token` on this page. */
export function isServeTokenRejected(token: string): boolean {
  return rejectedTokens.has(token);
}

/** Call `fn` when the server refuses the token (HTTP 401). Returns an unsubscribe. */
export function onServeTokenRejected(fn: RejectListener): () => void {
  rejectListeners.add(fn);
  return () => {
    rejectListeners.delete(fn);
  };
}

/**
 * The server refused `token` (HTTP 401): never offer it again on this page.
 *
 * Removes this tab's `sessionStorage` copy when it is that token, makes
 * {@link getServeToken} return `""` for the rest of the page load (a refused dashboard
 * entry is not retried either), and tells the listeners on every refusal, so whichever
 * view made the request can stop its streams and say why. `session` defaults to the browser's `sessionStorage`.
 */
export function rejectServeToken(token: string, session: StorageLike | null = storage("sessionStorage")): void {
  if (!token) return;
  rejectedTokens.add(token);
  try {
    if (session?.getItem(SESSION_TOKEN_KEY) === token) session.removeItem(SESSION_TOKEN_KEY);
  } catch {
    // Blocked storage holds no copy to remove.
  }
  if (cachedToken === token) cachedToken = "";
  for (const fn of [...rejectListeners]) {
    try {
      fn(token);
    } catch {
      // One listener's failure must not stop the others.
    }
  }
}

/** Forget the cached token, rejections and listeners. Tests only. */
export function resetServeTokenForTests(): void {
  cachedToken = null;
  rejectedTokens.clear();
  rejectListeners.clear();
}

/** `init` with `Authorization: Bearer <token>` added; other headers are kept. */
export function withBearer(token: string, init: RequestInit = {}): RequestInit {
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  return { ...init, headers };
}

/**
 * `fetch` with the serve token in the `Authorization` header, never in the URL.
 * A `401` answer rejects the token ({@link rejectServeToken}); the response is
 * returned either way.
 */
export async function authFetch(token: string, url: string, init?: RequestInit): Promise<Response> {
  const res = await fetch(url, withBearer(token, init));
  if (res.status === 401) rejectServeToken(token);
  return res;
}
