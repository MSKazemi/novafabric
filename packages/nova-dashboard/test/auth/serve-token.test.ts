/**
 * #278 — the topology viewer reads the serve token from its URL once, removes it from
 * the address bar, and sends it as `Authorization: Bearer` on every HTTP request.
 * Without a URL token it uses this tab's sessionStorage copy, then the dashboard's
 * same-origin connection, so a reload keeps working. A 401 rejects the token.
 */
import { readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";

import { afterEach, describe, expect, it, vi } from "vitest";

import {
  DASHBOARD_BASE_KEY,
  DASHBOARD_DEFAULT_BASE,
  DASHBOARD_ORIGINS,
  DASHBOARD_TOKEN_KEY,
  SESSION_TOKEN_KEY,
  TOPOLOGY_READY,
  TOPOLOGY_TOKEN,
  acquireServeToken,
  authFetch,
  consumeTokenFromUrl,
  dashboardTokenFor,
  getServeToken,
  isServeTokenRejected,
  onServeTokenRejected,
  rejectServeToken,
  resetServeTokenForTests,
  resolveServeToken,
  withBearer,
} from "../../src/auth/serveToken.js";
import {
  clusterEdgesUrl,
  clusterListUrl,
  clustersUrl,
  metricsSseUrl,
  mintStreamTicket,
  topologyStreamWsUrl,
} from "../../src/api/endpoints.js";

const LOC = { protocol: "http:", host: "127.0.0.1:4321", origin: "http://127.0.0.1:4321" };

function fakeHistory() {
  return { replaceState: vi.fn() };
}

afterEach(() => {
  resetServeTokenForTests();
  vi.unstubAllGlobals();
});

describe("consumeTokenFromUrl", () => {
  it("returns the token and strips it from the address bar, keeping other params and the hash", () => {
    const hist = fakeHistory();
    const token = consumeTokenFromUrl(
      { pathname: "/topology/", search: "?view=table&token=s3cr3t", hash: "#c=4" },
      hist,
    );
    expect(token).toBe("s3cr3t");
    expect(hist.replaceState).toHaveBeenCalledTimes(1);
    const url = hist.replaceState.mock.calls[0]![2] as string;
    expect(url).toBe("/topology/?view=table#c=4");
    expect(url).not.toContain("s3cr3t");
  });

  it("accepts access_token and strips both spellings", () => {
    const hist = fakeHistory();
    const token = consumeTokenFromUrl(
      { pathname: "/topology/", search: "?access_token=abc&token=", hash: "" },
      hist,
    );
    expect(token).toBe("abc");
    expect(hist.replaceState.mock.calls[0]![2]).toBe("/topology/");
  });

  it("prefers token over access_token", () => {
    const token = consumeTokenFromUrl(
      { pathname: "/topology/", search: "?access_token=b&token=a", hash: "" },
      fakeHistory(),
    );
    expect(token).toBe("a");
  });

  it("leaves the address bar alone when the URL carries no token", () => {
    const hist = fakeHistory();
    expect(consumeTokenFromUrl({ pathname: "/topology/", search: "?view=table", hash: "" }, hist)).toBe(
      "",
    );
    expect(hist.replaceState).not.toHaveBeenCalled();
  });

  it("still returns the token when history.replaceState throws", () => {
    const hist = {
      replaceState: vi.fn(() => {
        throw new Error("blocked");
      }),
    };
    expect(consumeTokenFromUrl({ pathname: "/topology/", search: "?token=t", hash: "" }, hist)).toBe(
      "t",
    );
  });
});

describe("getServeToken", () => {
  it("reads the URL once and serves later calls from memory", () => {
    const location = { pathname: "/topology/", search: "?token=s3cr3t", hash: "" };
    const history = {
      replaceState: vi.fn((_d: unknown, _u: string, url: string) => {
        location.search = url.includes("?") ? url.slice(url.indexOf("?")) : "";
      }),
    };
    vi.stubGlobal("window", { location, history });

    expect(getServeToken()).toBe("s3cr3t");
    expect(location.search).toBe("");
    // StrictMode renders twice; the second read must not lose the token.
    expect(getServeToken()).toBe("s3cr3t");
    expect(history.replaceState).toHaveBeenCalledTimes(1);
  });
});

/** An in-memory Storage stand-in. */
function memStore(init: Record<string, string> = {}) {
  const data = new Map(Object.entries(init));
  return {
    data,
    getItem: vi.fn((k: string) => (data.has(k) ? data.get(k)! : null)),
    setItem: vi.fn((k: string, v: string) => {
      data.set(k, v);
    }),
    removeItem: vi.fn((k: string) => {
      data.delete(k);
    }),
  };
}

function throwingStore() {
  return {
    getItem: vi.fn(() => {
      throw new Error("blocked");
    }),
    setItem: vi.fn(() => {
      throw new Error("blocked");
    }),
    removeItem: vi.fn(() => {
      throw new Error("blocked");
    }),
  };
}

const ORIGIN = "http://127.0.0.1:4321";

function page(search = "") {
  return { origin: ORIGIN, pathname: "/topology/", search, hash: "" };
}

describe("dashboardTokenFor (same-origin dashboard connection)", () => {
  it("uses the dashboard's token when its server is this origin", () => {
    const local = memStore({ [DASHBOARD_TOKEN_KEY]: "dash", [DASHBOARD_BASE_KEY]: ORIGIN });
    expect(dashboardTokenFor(ORIGIN, local)).toBe("dash");
  });

  it("matches on origin, not spelling (a trailing slash or path does not matter)", () => {
    const local = memStore({ [DASHBOARD_TOKEN_KEY]: "dash", [DASHBOARD_BASE_KEY]: `${ORIGIN}/` });
    expect(dashboardTokenFor(ORIGIN, local)).toBe("dash");
  });

  it("never uses a token saved for another server", () => {
    for (const base of ["http://127.0.0.1:8080", "http://localhost:4321", "https://127.0.0.1:4321"]) {
      const local = memStore({ [DASHBOARD_TOKEN_KEY]: "other", [DASHBOARD_BASE_KEY]: base });
      expect(dashboardTokenFor(ORIGIN, local), base).toBe("");
    }
  });

  it("an empty base means this origin; a missing base means the dashboard's default", () => {
    expect(
      dashboardTokenFor("http://127.0.0.1:9000", memStore({ [DASHBOARD_TOKEN_KEY]: "t", [DASHBOARD_BASE_KEY]: "" })),
    ).toBe("t");
    expect(dashboardTokenFor(DASHBOARD_DEFAULT_BASE, memStore({ [DASHBOARD_TOKEN_KEY]: "t" }))).toBe("t");
    expect(dashboardTokenFor("http://127.0.0.1:9000", memStore({ [DASHBOARD_TOKEN_KEY]: "t" }))).toBe("");
  });

  it("gives nothing for no entry, an unparsable base, missing or blocked storage", () => {
    expect(dashboardTokenFor(ORIGIN, memStore())).toBe("");
    expect(
      dashboardTokenFor(ORIGIN, memStore({ [DASHBOARD_TOKEN_KEY]: "t", [DASHBOARD_BASE_KEY]: "not a url" })),
    ).toBe("");
    expect(dashboardTokenFor(ORIGIN, null)).toBe("");
    expect(dashboardTokenFor(ORIGIN, throwingStore())).toBe("");
  });
});

describe("resolveServeToken: URL, then sessionStorage, then the dashboard's entry", () => {
  it("a URL hand-off wins, is stripped, and is kept in sessionStorage for a reload", () => {
    const hist = fakeHistory();
    const local = memStore({ [DASHBOARD_TOKEN_KEY]: "dash", [DASHBOARD_BASE_KEY]: ORIGIN });
    const session = memStore({ [SESSION_TOKEN_KEY]: "old" });
    expect(resolveServeToken({ location: page("?token=handoff"), history: hist, local, session })).toBe(
      "handoff",
    );
    expect(hist.replaceState).toHaveBeenCalledTimes(1);
    expect(session.data.get(SESSION_TOKEN_KEY)).toBe("handoff");
  });

  it("a reload after a hand-off reads sessionStorage, with nothing in the URL", () => {
    const session = memStore();
    resolveServeToken({ location: page("?token=handoff"), history: fakeHistory(), local: null, session });
    const hist = fakeHistory();
    expect(resolveServeToken({ location: page(), history: hist, local: memStore(), session })).toBe("handoff");
    expect(hist.replaceState).not.toHaveBeenCalled();
  });

  it("same origin: the dashboard's entry, and nothing is copied to sessionStorage", () => {
    const local = memStore({ [DASHBOARD_TOKEN_KEY]: "dash", [DASHBOARD_BASE_KEY]: ORIGIN });
    const session = memStore();
    expect(resolveServeToken({ location: page(), history: fakeHistory(), local, session })).toBe("dash");
    expect(session.setItem).not.toHaveBeenCalled();
  });

  it("this tab's handed-over token beats an older same-origin dashboard entry after a reload", () => {
    const local = memStore({ [DASHBOARD_TOKEN_KEY]: "stale", [DASHBOARD_BASE_KEY]: ORIGIN });
    const session = memStore();
    resolveServeToken({ location: page("?token=fresh"), history: fakeHistory(), local, session });
    // The reload: nothing in the URL, the dashboard's entry is still the old one.
    expect(resolveServeToken({ location: page(), history: fakeHistory(), local, session })).toBe("fresh");
  });

  it("falls back to sessionStorage when the dashboard's entry is for another server", () => {
    const local = memStore({ [DASHBOARD_TOKEN_KEY]: "other", [DASHBOARD_BASE_KEY]: "http://127.0.0.1:8080" });
    const session = memStore({ [SESSION_TOKEN_KEY]: "mine" });
    expect(resolveServeToken({ location: page(), history: fakeHistory(), local, session })).toBe("mine");
  });

  it("gives an empty token when there is none anywhere, and survives blocked storage", () => {
    expect(resolveServeToken({ location: page(), history: fakeHistory(), local: null, session: null })).toBe("");
    expect(
      resolveServeToken({
        location: page(),
        history: fakeHistory(),
        local: throwingStore(),
        session: throwingStore(),
      }),
    ).toBe("");
    expect(
      resolveServeToken({
        location: page("?token=t"),
        history: fakeHistory(),
        local: throwingStore(),
        session: throwingStore(),
      }),
    ).toBe("t");
  });

  it("getServeToken reads the browser's storages", () => {
    const local = memStore({ [DASHBOARD_TOKEN_KEY]: "dash", [DASHBOARD_BASE_KEY]: ORIGIN });
    vi.stubGlobal("window", {
      location: page(),
      history: fakeHistory(),
      localStorage: local,
      sessionStorage: memStore(),
    });
    expect(getServeToken()).toBe("dash");
  });
});

describe("a 401 rejects the token", () => {
  it("authFetch on a 401 drops the tab's copy, stops offering the token and tells the listeners", async () => {
    const session = memStore();
    const location = page("?token=t1");
    vi.stubGlobal("window", {
      location,
      history: { replaceState: vi.fn((_d: unknown, _u: string, url: string) => { location.search = url.includes("?") ? url.slice(url.indexOf("?")) : ""; }) },
      localStorage: memStore(),
      sessionStorage: session,
    });
    expect(getServeToken()).toBe("t1");
    expect(session.data.get(SESSION_TOKEN_KEY)).toBe("t1");
    const heard = vi.fn();
    onServeTokenRejected(heard);
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 401 })));

    const res = await authFetch("t1", "/topology/clusters");

    expect(res.status).toBe(401);
    expect(session.data.has(SESSION_TOKEN_KEY)).toBe(false);
    expect(getServeToken()).toBe("");
    expect(isServeTokenRejected("t1")).toBe(true);
    expect(heard).toHaveBeenCalledWith("t1");
  });

  it("a refused same-origin dashboard entry is not offered again on this page", async () => {
    const local = memStore({ [DASHBOARD_TOKEN_KEY]: "dash", [DASHBOARD_BASE_KEY]: ORIGIN });
    vi.stubGlobal("window", { location: page(), history: fakeHistory(), localStorage: local, sessionStorage: memStore() });
    const fetchMock = vi.fn(async () => new Response("", { status: 401 }));
    vi.stubGlobal("fetch", fetchMock);
    const token = getServeToken();
    expect(token).toBe("dash");
    await authFetch(token, "/topology/clusters");
    // The next caller gets no token, so nothing is sent with the dead one again.
    expect(getServeToken()).toBe("");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    // The dashboard owns its entry; the viewer leaves it alone.
    expect(local.data.get(DASHBOARD_TOKEN_KEY)).toBe("dash");
  });

  it("other answers reject nothing", async () => {
    const heard = vi.fn();
    onServeTokenRejected(heard);
    for (const status of [200, 403, 404, 500]) {
      vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status })));
      await authFetch("ok", "/topology/clusters");
    }
    expect(heard).not.toHaveBeenCalled();
    expect(isServeTokenRejected("ok")).toBe(false);
  });

  it("removes only its own token from sessionStorage, and survives blocked storage and a throwing listener", () => {
    const session = memStore({ [SESSION_TOKEN_KEY]: "other" });
    rejectServeToken("t", session);
    expect(session.data.get(SESSION_TOKEN_KEY)).toBe("other");
    const later = vi.fn();
    onServeTokenRejected(() => {
      throw new Error("boom");
    });
    onServeTokenRejected(later);
    expect(() => rejectServeToken("u", throwingStore())).not.toThrow();
    expect(later).toHaveBeenCalledWith("u");
  });

  it("an unsubscribed listener hears nothing", () => {
    const fn = vi.fn();
    const off = onServeTokenRejected(fn);
    off();
    rejectServeToken("t", memStore());
    expect(fn).not.toHaveBeenCalled();
  });
});

describe("the storage keys are the dashboard's", () => {
  // The dashboard writes its connection in ui/dashboard/src/lib/api.ts; a rename on
  // either side would silently send every same-origin viewer to the error screen.
  const apiTs = readFileSync(
    join(dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "..", "ui", "dashboard", "src", "lib", "api.ts"),
    "utf8",
  );

  it("pins the shared keys and default", () => {
    expect(DASHBOARD_TOKEN_KEY).toBe("novafabric.serve-token");
    expect(DASHBOARD_BASE_KEY).toBe("novafabric.serve-base");
    expect(DASHBOARD_DEFAULT_BASE).toBe("http://127.0.0.1:4321");
  });

  it("matches what the dashboard declares", () => {
    expect(apiTs).toMatch(/TOKEN_KEY = 'novafabric\.serve-token';/);
    expect(apiTs).toMatch(/BASE_KEY = 'novafabric\.serve-base';/);
    expect(apiTs).toContain(`localStorage.getItem(BASE_KEY) ?? '${DASHBOARD_DEFAULT_BASE}'`);
  });
});

describe("HTTP requests carry the token in a header, not the URL", () => {
  it("every HTTP endpoint URL is token-free", () => {
    for (const url of [clustersUrl(LOC), clusterEdgesUrl(LOC), clusterListUrl(LOC)]) {
      expect(url).not.toMatch(/token/i);
    }
  });

  it("authFetch sends Authorization: Bearer and keeps the caller's headers", async () => {
    const fetchMock = vi.fn(async () => new Response("[]"));
    vi.stubGlobal("fetch", fetchMock);

    await authFetch("s3cr3t", clustersUrl(LOC), {
      headers: { Accept: "application/vnd.apache.arrow.stream" },
    });
    await authFetch("s3cr3t", "/api/tv5/windows");

    expect(fetchMock).toHaveBeenCalledTimes(2);
    for (const [url, init] of fetchMock.mock.calls as unknown as Array<[string, RequestInit]>) {
      expect(url).not.toContain("s3cr3t");
      expect(url).not.toMatch(/[?&](access_)?token=/);
      expect(new Headers(init.headers).get("Authorization")).toBe("Bearer s3cr3t");
    }
    const first = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(new Headers(first[1].headers).get("Accept")).toBe("application/vnd.apache.arrow.stream");
  });

  it("withBearer adds no header when there is no token", () => {
    expect(new Headers(withBearer("").headers).has("Authorization")).toBe(false);
  });

  it("the header-less transports carry a ticket, URL-encoded", () => {
    expect(topologyStreamWsUrl("a b", LOC)).toBe("ws://127.0.0.1:4321/topology/stream?ticket=a%20b");
    expect(topologyStreamWsUrl("t", { ...LOC, protocol: "https:" })).toBe(
      "wss://127.0.0.1:4321/topology/stream?ticket=t",
    );
    expect(metricsSseUrl("t", LOC)).toBe("http://127.0.0.1:4321/metrics/stream?ticket=t");
  });

  it("a ticket is asked for with the token in the header", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ ticket: "one-time" })));
    vi.stubGlobal("fetch", fetchMock);

    await expect(mintStreamTicket("s3cr3t", "metrics")).resolves.toBe("one-time");
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/stream-ticket");
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify({ stream: "metrics" }));
    expect(new Headers(init.headers).get("Authorization")).toBe("Bearer s3cr3t");
  });
});

/** Drop block comments and `//` line comments (not the `//` of `ws://` or `${proto}//`). */
function stripComments(text: string): string {
  return text.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|\s)\/\/[^\n]*/g, "$1");
}

/** A direct `fetch(` call in any layout (`fetch (`, `window.fetch(`), not `authFetch(`. */
const DIRECT_FETCH = /\bfetch\s*\(/;

/** The token put into a URL: a `?token=` / `&access_token=` literal or a searchParams write. */
const TOKEN_IN_URL = [
  /[?&](access_)?token=/,
  /\.(set|append)\s*\(\s*["'`](access_)?token["'`]/,
];

function putsTokenInUrl(text: string): boolean {
  const code = stripComments(text);
  return TOKEN_IN_URL.some((re) => re.test(code));
}

describe("source guard patterns", () => {
  it("catch the token in a URL in any layout", () => {
    for (const sample of [
      'const u = "/x?token=" + t;',
      "const u = `/x?a=1&token=${t}`;",
      "const u = `/x?access_token=${t}`;",
      'url.searchParams.set("token", t);',
      "url.searchParams.append(\n  'access_token',\n  t,\n);",
      "params.set( `token` , t)",
    ]) {
      expect(putsTokenInUrl(sample), sample).toBe(true);
    }
  });

  it("ignore comments and token-free code", () => {
    for (const sample of [
      "// opened as /topology/?token=…",
      "/* builds ?token= for the socket */",
      "const u = `${proto}//${host}/topology/stream`;",
      'params.delete("token");',
    ]) {
      expect(putsTokenInUrl(sample), sample).toBe(false);
    }
  });

  it("catch a direct fetch in any layout, not authFetch", () => {
    for (const sample of ["fetch(url)", "fetch (url)", "window.fetch(\n url)", "await fetch\n(url)"]) {
      expect(DIRECT_FETCH.test(stripComments(sample)), sample).toBe(true);
    }
    expect(DIRECT_FETCH.test("authFetch(token, url)")).toBe(false);
  });
});

describe("source guard", () => {
  const srcDir = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "src");

  function sourceFiles(dir: string): string[] {
    return readdirSync(dir).flatMap((name) => {
      const path = join(dir, name);
      if (statSync(path).isDirectory()) return name === "__tests__" ? [] : sourceFiles(path);
      return /\.(ts|tsx)$/.test(name) ? [path] : [];
    });
  }

  const files = sourceFiles(srcDir).map((path) => ({
    rel: relative(srcDir, path).split("\\").join("/"),
    text: readFileSync(path, "utf8"),
  }));

  it("finds the viewer's sources", () => {
    expect(files.map((f) => f.rel)).toEqual(
      expect.arrayContaining(["App.tsx", "api/endpoints.ts", "components/topology/TV5Panel.tsx"]),
    );
  });

  it("no module calls fetch() directly; requests go through authFetch", () => {
    const offenders = files
      .filter((f) => f.rel !== "auth/serveToken.ts" && DIRECT_FETCH.test(stripComments(f.text)))
      .map((f) => f.rel);
    expect(offenders).toEqual([]);
  });

  it("no module puts the token in a URL", () => {
    const offenders = files.filter((f) => putsTokenInUrl(f.text)).map((f) => f.rel);
    expect(offenders).toEqual([]);
  });
});

describe("acquireServeToken: the hand-off from the opening dashboard", () => {
  const OWN = "http://127.0.0.1:8080";
  const DASHBOARD = "http://127.0.0.1:4321";

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    resetServeTokenForTests();
  });

  function memory() {
    const data = new Map<string, string>();
    return {
      getItem: (k: string) => data.get(k) ?? null,
      setItem: (k: string, v: string) => void data.set(k, v),
      removeItem: (k: string) => void data.delete(k),
      size: () => data.size,
    };
  }

  /** A window opened by `opener`, which the test can speak through. */
  function viewer(opener: { postMessage: ReturnType<typeof vi.fn> } | null, search = "") {
    const listeners = new Set<(e: MessageEvent) => void>();
    return {
      opener: opener as unknown,
      location: { search, origin: OWN },
      addEventListener: (_: "message", fn: (e: MessageEvent) => void) => void listeners.add(fn),
      removeEventListener: (_: "message", fn: (e: MessageEvent) => void) => void listeners.delete(fn),
      say: (source: unknown, data: unknown, origin: string = DASHBOARD) => {
        for (const fn of [...listeners]) fn({ source, data, origin } as MessageEvent);
      },
      listening: () => listeners.size,
    };
  }

  it("asks the opener and keeps the answer in memory only", async () => {
    const session = memory();
    const local = memory();
    vi.stubGlobal("window", { sessionStorage: session, localStorage: local });
    const opener = { postMessage: vi.fn() };
    const win = viewer(opener);

    const pending = acquireServeToken(win, 1000);
    expect(opener.postMessage.mock.calls).toEqual([[{ type: TOPOLOGY_READY }, "*"]]);
    win.say(opener, { type: TOPOLOGY_TOKEN, token: "handed" });

    await expect(pending).resolves.toBe("handed");
    expect(session.size()).toBe(0);
    expect(local.size()).toBe(0);
    // The link stays: a reload asks again.
    expect(win.opener).toBe(opener);
    expect(win.listening()).toBe(0);
    expect(getServeToken()).toBe("handed");
  });

  it("asks the opener again on the next page load", async () => {
    const opener = { postMessage: vi.fn() };
    const win = viewer(opener);
    for (const token of ["first", "second"]) {
      const pending = acquireServeToken(win, 1000);
      win.say(opener, { type: TOPOLOGY_TOKEN, token });
      await expect(pending).resolves.toBe(token);
      resetServeTokenForTests(); // a reload: module state is gone
    }
    expect(opener.postMessage).toHaveBeenCalledTimes(2);
  });

  it.each([...DASHBOARD_ORIGINS, OWN])("takes a token from a dashboard origin: %s", async (origin) => {
    const opener = { postMessage: vi.fn() };
    const win = viewer(opener);
    const pending = acquireServeToken(win, 1000);
    win.say(opener, { type: TOPOLOGY_TOKEN, token: "handed" }, origin);
    await expect(pending).resolves.toBe("handed");
  });

  it.each([
    "http://127.0.0.1:9999",
    "http://evil.example",
    "http://127.0.0.1:4321.evil.example",
    "https://127.0.0.1:4321",
    "null",
    "",
  ])("refuses a token from the opener at another origin: %j", async (origin) => {
    vi.useFakeTimers();
    const opener = { postMessage: vi.fn() };
    const win = viewer(opener);
    const pending = acquireServeToken(win, 1000);
    win.say(opener, { type: TOPOLOGY_TOKEN, token: "planted" }, origin);
    await vi.advanceTimersByTimeAsync(1000);
    await expect(pending).resolves.toBe("");
    expect(win.listening()).toBe(0);
  });

  it("takes a token from the opener only", async () => {
    vi.useFakeTimers();
    const opener = { postMessage: vi.fn() };
    const win = viewer(opener);

    const pending = acquireServeToken(win, 1000);
    win.say({}, { type: TOPOLOGY_TOKEN, token: "from-elsewhere" });
    win.say(opener, { type: "other", token: "x" });
    win.say(opener, { type: TOPOLOGY_TOKEN, token: 7 });
    await vi.advanceTimersByTimeAsync(1000);

    await expect(pending).resolves.toBe("");
    expect(win.listening()).toBe(0);
  });

  it("does not ask when the URL carries a token, or there is no opener", async () => {
    const opener = { postMessage: vi.fn() };
    await acquireServeToken(viewer(opener, "?token=printed-link"), 1000);
    expect(opener.postMessage).not.toHaveBeenCalled();
    resetServeTokenForTests();
    const alone = viewer(null);
    await acquireServeToken(alone, 1000);
    expect(alone.listening()).toBe(0);
  });
});
