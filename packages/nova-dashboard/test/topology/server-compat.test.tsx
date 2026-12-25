// @vitest-environment jsdom
/**
 * The viewer names a server whose API contract or stream protocols differ from its own,
 * and says nothing when the server's answer shows no difference or cannot be read.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../src/renderer/renderer.js", () => ({
  SigmaRenderer: class {
    setNodeClickHandler(): void {}
    fit(): void {}
    destroy(): void {}
    restoreForceLayout(): void {}
    graphReplaced(): void {}
  },
}));
vi.mock("../../src/tdp/client.js", () => ({
  TDPClient: class {
    connect(): void {}
    disconnect(): void {}
    onTopologyDelta(): void {}
    onMetricFrame(): void {}
    onStreamStatus(): void {}
    onSubgraphExpand(): void {}
    sendExpandRequest(): void {}
  },
}));
vi.mock("../../src/graph/model.js", () => ({
  GraphologyModel: class {
    setFA2Worker(): void {}
    applyClusterLayer(): void {}
    applyClusterEdges(): void {}
  },
}));
vi.mock("../../src/auth/serveToken.js", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../src/auth/serveToken.js")>()),
  getServeToken: () => "tok",
}));
vi.mock("@react-three/fiber", () => ({ Canvas: () => null }));
vi.mock("@react-three/drei", () => ({ OrbitControls: () => null, Text: () => null }));

import App from "../../src/App.js";
import {
  compatibilityNotice,
  DECODED_ADS_SCHEMA_IDS,
  TDP_SUBPROTOCOL,
} from "../../src/api/serverCompat.js";

function body(over: Record<string, unknown> = {}, protocols: Record<string, unknown> = {}) {
  return {
    api_contract: "1.9",
    identity: {
      format_version: 1,
      topology_protocols: {
        tdp: [TDP_SUBPROTOCOL],
        ads_schema_ids: [...DECODED_ADS_SCHEMA_IDS, "ads.v1.metric_frame"],
        ...protocols,
      },
    },
    ...over,
  };
}

describe("compatibilityNotice", () => {
  it("says nothing for a matching server, or one with a higher minor", () => {
    expect(compatibilityNotice(body())).toBeNull();
    expect(compatibilityNotice(body({ api_contract: "1.42" }))).toBeNull();
  });

  it("names a different contract major", () => {
    expect(compatibilityNotice(body({ api_contract: "2.0" }))).toMatch(/API contract 2\.0.*built for 1\.x/);
  });

  it("names a missing stream protocol and missing data formats", () => {
    const notice = compatibilityNotice(body({}, { tdp: ["nova-tdp-v2"], ads_schema_ids: ["ads.v2.delta_event"] }));
    expect(notice).toContain("nova-tdp-v1");
    expect(notice).toContain("ads.v1.delta_event");
    expect(notice).toContain("Reload the page");
  });

  it("says nothing about what it cannot read", () => {
    for (const unreadable of [
      null,
      "1.9",
      [],
      {},
      body({ api_contract: "two" }),
      body({ identity: undefined }),
      body({ identity: { format_version: 2, topology_protocols: { tdp: [] } } }),
      body({}, { tdp: "nova-tdp-v2", ads_schema_ids: [1] }),
    ]) {
      expect(compatibilityNotice(unreadable), JSON.stringify(unreadable)).toBeNull();
    }
  });
});

describe("the viewer", () => {
  let version: () => Response;
  let signal: AbortSignal | null | undefined;
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    signal = undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.endsWith("/api/version")) {
          signal = init?.signal;
          return version();
        }
        if (url.endsWith("/topology/clusters")) return new Response(new ArrayBuffer(0));
        return Response.json([]);
      }),
    );
    vi.stubGlobal("Worker", class { terminate(): void {} });
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation((() => ({})) as never);
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  async function renderApp(): Promise<void> {
    await act(async () => {
      root.render(<App />);
    });
    for (let i = 0; i < 5; i++) await act(async () => { await Promise.resolve(); });
  }

  it("shows the notice and keeps the views", async () => {
    version = () => Response.json(body({ api_contract: "2.0" }));
    await renderApp();
    await vi.waitFor(() =>
      expect(container.querySelector('[role="alert"]')?.textContent).toMatch(/does not match the server/),
    );
    expect(container.querySelector('[aria-label="Agent topology graph"]')).not.toBeNull();
  });

  it("shows nothing when /api/version is refused or absent", async () => {
    for (const code of [403, 404]) {
      version = () => new Response("no", { status: code });
      await renderApp();
      expect(container.querySelector('[role="alert"]'), String(code)).toBeNull();
      expect(container.textContent).not.toMatch(/Nova Dashboard error/);
    }
  });

  it("aborts the read when the page goes away", async () => {
    version = () => Response.json(body());
    await renderApp();
    expect(signal?.aborted).toBe(false);
    act(() => root.unmount());
    expect(signal?.aborted).toBe(true);
    root = createRoot(container);
  });
});
