// @vitest-environment jsdom
/**
 * #278 — rendered components send the serve token as `Authorization: Bearer`, never
 * in a request URL. Complements the source guard in serve-token.test.ts.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// The 3D canvas needs WebGL, which jsdom does not have; the requests are what matter here.
vi.mock("@react-three/fiber", () => ({ Canvas: () => null }));
vi.mock("@react-three/drei", () => ({ OrbitControls: () => null, Text: () => null }));

import { TableView } from "../../src/components/topology/TableView.js";
import { TreemapView } from "../../src/components/topology/TreemapView.js";
import { TV5Panel } from "../../src/components/topology/TV5Panel.js";

const TOKEN = "s3cr3t-token";

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

class FakeWebSocket {
  static urls: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  constructor(url: string) {
    FakeWebSocket.urls.push(url);
  }
  send(): void {}
  close(): void {}
}

class FakeResizeObserver {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

let fetchMock: ReturnType<typeof vi.fn>;
let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  FakeWebSocket.urls = [];
  fetchMock = vi.fn(async (url: string) => {
    if (url === "/api/stream-ticket") return jsonResponse({ ticket: "one-time" });
    if (url.endsWith("/api/tv5/windows")) {
      return jsonResponse([{ windowId: "w1", timestamp: 1, tier: "hot" }]);
    }
    if (url.includes("/api/tv5/snapshot/")) return jsonResponse({ positions: {}, edges: [] });
    return jsonResponse([{ cluster_id: 1, agent_count: 3, inter_cluster_edges: 0 }]);
  });
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("WebSocket", FakeWebSocket);
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

function requests(): Array<{ url: string; auth: string | null }> {
  return (fetchMock.mock.calls as Array<[string, RequestInit | undefined]>).map(([url, init]) => ({
    url,
    auth: new Headers(init?.headers).get("Authorization"),
  }));
}

function expectHeaderOnlyAuth(): void {
  const made = requests();
  expect(made.length).toBeGreaterThan(0);
  for (const { url, auth } of made) {
    expect(url).not.toContain(TOKEN);
    expect(url).not.toMatch(/[?&](access_)?token=/);
    expect(auth).toBe(`Bearer ${TOKEN}`);
  }
}

describe("viewer components send the token as a header", () => {
  it("TableView", async () => {
    await act(async () => {
      root.render(<TableView token={TOKEN} onSelectCluster={() => {}} />);
    });
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(requests().map((r) => r.url)).toEqual([`${window.location.origin}/topology/cluster-list`]);
    expectHeaderOnlyAuth();
  });

  it("TreemapView", async () => {
    await act(async () => {
      root.render(<TreemapView token={TOKEN} onSelectCluster={() => {}} />);
    });
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(requests().map((r) => r.url)).toEqual([`${window.location.origin}/topology/cluster-list`]);
    expectHeaderOnlyAuth();
  });

  it("TV5Panel: windows and snapshot over HTTP with the header; the WebSocket has a ticket", async () => {
    await act(async () => {
      root.render(<TV5Panel token={TOKEN} />);
    });
    await vi.waitFor(() => expect(FakeWebSocket.urls.length).toBeGreaterThan(0));
    await vi.waitFor(() =>
      expect(requests().map((r) => r.url)).toContain("/api/tv5/snapshot/w1"),
    );
    expect(requests().map((r) => r.url)).toContain("/api/stream-ticket");
    expectHeaderOnlyAuth();

    for (const url of FakeWebSocket.urls) {
      expect(url).toMatch(/\/api\/tv5\/ws\?ticket=one-time$/);
      expect(url).not.toContain(TOKEN);
    }
  });
});
