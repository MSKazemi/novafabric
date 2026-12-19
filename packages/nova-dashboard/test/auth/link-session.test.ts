/**
 * The viewer's side of a `nova serve` link: the single-use ticket is exchanged for
 * a cookie, and requests then carry the page header, never a token.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  SESSION_TOKEN_KEY,
  authFetch,
  cookieSession,
  missingTokenMessage,
  getServeToken,
  resetServeTokenForTests,
  signInFromLink,
} from "../../src/auth/serveToken.js";

afterEach(() => {
  resetServeTokenForTests();
  vi.unstubAllGlobals();
});

function page(search: string) {
  const stored = new Map<string, string>();
  return {
    stored,
    location: { pathname: "/topology/", search, hash: "#tv5", origin: "http://127.0.0.1:4321" },
    local: null,
    history: { replaceState: vi.fn() },
    session: {
      getItem: (k: string) => stored.get(k) ?? null,
      setItem: (k: string, v: string) => void stored.set(k, v),
      removeItem: (k: string) => void stored.delete(k),
    },
  };
}

function answer(status: number, body: unknown = { expires_in: 28800, page_key: "key-1" }) {
  const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) =>
    new Response(JSON.stringify(body), { status }),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("signInFromLink", () => {
  it("exchanges the ticket and keeps only the page key of the cookie session", async () => {
    const fetchMock = answer(200);
    const p = page("?ticket=one-time&view=table");
    const held = cookieSession("key-1");
    expect(await signInFromLink(p)).toBe(held);
    expect(p.history.replaceState.mock.calls[0]![2]).toBe("/topology/?view=table#tv5");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/session");
    expect(init!.body).toBe(JSON.stringify({ ticket: "one-time" }));
    expect(p.stored.get(SESSION_TOKEN_KEY)).toBe(held);
    expect(getServeToken()).toBe(held);

    await authFetch(held, "/topology/clusters");
    const headers = new Headers(fetchMock.mock.calls[1]![1]!.headers);
    expect(headers.get("x-nova-session")).toBe("key-1");
    expect(headers.has("authorization")).toBe(false);
  });

  it("sends the key it already holds, so that session is replaced, not orphaned", async () => {
    const fetchMock = answer(200);
    const p = page("?ticket=again");
    p.stored.set(SESSION_TOKEN_KEY, cookieSession("held-key"));
    await signInFromLink(p);
    expect(new Headers(fetchMock.mock.calls[0]![1]!.headers).get("x-nova-session")).toBe("held-key");
  });

  it("stores nothing for a used ticket, or an answer without a page key", async () => {
    for (const [status, body] of [[401, {}], [200, {}]] as const) {
      answer(status, body);
      const p = page("?ticket=used");
      expect(await signInFromLink(p)).toBe("");
      expect(p.stored.size).toBe(0);
      expect(p.history.replaceState.mock.calls[0]![2]).toBe("/topology/#tv5");
    }
  });

  it("does not sign in with a token from the URL, only removes it", async () => {
    const fetchMock = answer(200);
    const p = page("?token=long-lived&access_token=other");
    expect(await signInFromLink(p)).toBe("");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(p.stored.size).toBe(0);
    expect(p.history.replaceState.mock.calls[0]![2]).toBe("/topology/#tv5");
  });

  it("does nothing without a credential in the URL", async () => {
    const fetchMock = answer(200);
    const p = page("?view=table");
    expect(await signInFromLink(p)).toBe("");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(p.history.replaceState).not.toHaveBeenCalled();
  });

  it("says why there is no token, and how to get a new link", async () => {
    expect(missingTokenMessage()).toMatch(/^Missing serve token\..*nova serve --new-link --topology/);
    answer(401, {});
    await signInFromLink(page("?ticket=used"));
    expect(missingTokenMessage()).toMatch(/used or has expired.*nova serve --new-link --topology/);
    resetServeTokenForTests();
    expect(missingTokenMessage()).toMatch(/^Missing serve token/);
  });
});
