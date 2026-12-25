// @vitest-environment jsdom
/**
 * The 3D view's code (Three.js) is loaded when the view is opened, not with the page.
 *
 * - The page, its 2D views and its lists do not load the panel's module; the 3D button does.
 * - While it loads the page says so; when it cannot be loaded the page says that too, with
 *   a Retry, and the other views stay usable.
 * - Retry removes itself from the page: keyboard focus stays in the 3D view, not on <body>.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const panel = vi.hoisted(() => ({ loads: 0 }));
vi.mock("../../src/components/topology/TV5Panel.js", () => {
  panel.loads += 1;
  return { TV5Panel: ({ token }: { token: string }) => <p>3D panel for {token}</p> };
});

vi.mock("../../src/renderer/renderer.js", () => ({
  SigmaRenderer: class {
    setNodeClickHandler(): void {}
    fit(): void {}
    applyLayeredLayout(): void {}
    restoreForceLayout(): void {}
    graphReplaced(): void {}
    destroy(): void {}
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

import App from "../../src/App.js";
import { LOADING_3D, LazyTV5Panel, type PanelModule } from "../../src/components/topology/LazyTV5Panel.js";

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal("fetch", async (url: string) =>
    url.endsWith("/topology/clusters") ? new Response(new ArrayBuffer(0)) : Response.json([]));
  vi.stubGlobal("Worker", class { terminate(): void {} });
  vi.stubGlobal("ResizeObserver", class { observe(): void {} disconnect(): void {} });
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({} as never);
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

function button(label: string): HTMLButtonElement {
  const b = [...container.querySelectorAll("button")].find((x) => x.textContent === label);
  if (!b) throw new Error(`no button ${label}`);
  return b;
}

const click = (label: string) => act(async () => { button(label).click(); });

/** A load whose end the test decides. */
function deferred() {
  let resolve!: (m: PanelModule) => void;
  let reject!: (e: Error) => void;
  const promise = new Promise<PanelModule>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

const PANEL: PanelModule = { TV5Panel: () => <p>the 3D panel</p> };

describe("the page", () => {
  it("loads the 3D panel's module only when the 3D view is opened", async () => {
    await act(async () => { root.render(<App />); });
    for (const view of ["Call-graph", "Treemap", "Table", "Cluster"]) await click(view);
    expect(panel.loads, "the 3D module, before the view is opened").toBe(0);

    await click("3D (experimental)");
    await vi.waitFor(() => expect(container.textContent).toContain("3D panel for tok"));
    expect(panel.loads).toBe(1);
  });
});

describe("the 3D view while its code loads", () => {
  it("says that it is loading, then shows the panel", async () => {
    const load = deferred();
    await act(async () => { root.render(<LazyTV5Panel token="t" load={() => load.promise} />); });
    const view = container.querySelector<HTMLElement>('[role="region"]')!;
    expect(view.getAttribute("aria-label")).toBe("3D view");
    expect(view.getAttribute("aria-busy")).toBe("true");
    expect(container.querySelector('[role="status"]')?.textContent).toBe(LOADING_3D);

    await act(async () => { load.resolve(PANEL); });
    expect(container.textContent).toBe("the 3D panel");
    expect(view.getAttribute("aria-busy")).toBe("false");
    expect(document.activeElement, "opening the view does not move focus").toBe(document.body);
  });

  it("says why it could not be loaded; Retry loads it and keeps focus in the view", async () => {
    const loads = [deferred(), deferred(), deferred()];
    const load = vi.fn(() => loads[load.mock.calls.length - 1]!.promise);
    await act(async () => { root.render(<LazyTV5Panel token="t" load={load} />); });
    const view = container.querySelector<HTMLElement>('[role="region"]')!;

    for (const failed of [0, 1]) {
      await act(async () => { loads[failed]!.reject(new Error("chunk unreachable")); });
      const alert = container.querySelector('[role="alert"]');
      expect(alert?.textContent).toContain("The 3D view could not be loaded");
      expect(alert?.textContent).toContain("chunk unreachable");
      expect(alert?.textContent).toMatch(/reload the page/);
      expect(container.querySelector('[role="status"]')).toBeNull();
      expect(view.getAttribute("aria-busy")).toBe("false");

      button("Retry").focus();
      await click("Retry");
      expect(container.querySelector('[role="alert"]')).toBeNull();
      expect(container.querySelector('[role="status"]')?.textContent).toBe(LOADING_3D);
      expect(document.activeElement).toBe(view);
    }

    await act(async () => { loads[2]!.resolve(PANEL); });
    expect(container.textContent).toBe("the 3D panel");
    expect(document.activeElement).toBe(view);
    expect(load).toHaveBeenCalledTimes(3);
  });

  it("ignores a load that ends after the view was left", async () => {
    const load = deferred();
    await act(async () => { root.render(<LazyTV5Panel token="t" load={() => load.promise} />); });
    await act(async () => { root.render(<p>another view</p>); });
    await act(async () => { load.reject(new Error("late")); });
    expect(container.textContent).toBe("another view");
  });
});
