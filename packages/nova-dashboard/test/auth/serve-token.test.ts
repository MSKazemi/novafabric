/**
 * #278 — the topology viewer reads the serve token from its URL once, removes it from
 * the address bar, and sends it as `Authorization: Bearer` on every HTTP request.
 */
import { readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";

import { afterEach, describe, expect, it, vi } from "vitest";

import {
  authFetch,
  consumeTokenFromUrl,
  getServeToken,
  resetServeTokenForTests,
  withBearer,
} from "../../src/auth/serveToken.js";
import {
  clusterEdgesUrl,
  clusterListUrl,
  clustersUrl,
  metricsSseUrl,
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

  it("only the header-less transports keep ?token=, URL-encoded", () => {
    expect(topologyStreamWsUrl("a b", LOC)).toBe("ws://127.0.0.1:4321/topology/stream?token=a%20b");
    expect(topologyStreamWsUrl("t", { ...LOC, protocol: "https:" })).toBe(
      "wss://127.0.0.1:4321/topology/stream?token=t",
    );
    expect(metricsSseUrl("t", LOC)).toBe("http://127.0.0.1:4321/metrics/stream?token=t");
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
    expect(files.map((f) => f.rel)).toContain("App.tsx");
  });

  it("no module calls fetch() directly; requests go through authFetch", () => {
    const offenders = files
      .filter((f) => f.rel !== "auth/serveToken.ts" && /\bfetch\(/.test(f.text))
      .map((f) => f.rel);
    expect(offenders).toEqual([]);
  });

  it("only the WebSocket / EventSource URL builders put the token in a query string", () => {
    const offenders = files
      .filter((f) => /token=\$\{/.test(f.text))
      .map((f) => f.rel)
      .sort();
    expect(offenders).toEqual(["api/endpoints.ts", "components/topology/TV5Panel.tsx"]);
  });
});
