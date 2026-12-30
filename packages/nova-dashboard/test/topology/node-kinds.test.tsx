// @vitest-environment jsdom
/**
 * The 3D view tells node kinds apart by shape and says the shapes in words, not by colour
 * alone (WCAG 2.2 1.4.1).
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// The 3D canvas needs WebGL, which jsdom does not have.
vi.mock("@react-three/fiber", () => ({ Canvas: () => null }));
vi.mock("@react-three/drei", () => ({ OrbitControls: () => null, Text: () => null }));

import { TV5Panel } from "../../src/components/topology/TV5Panel.js";
import { nodeShape, shapeLegend } from "../../src/components/topology/nodeShapes.js";
import { useTV5Store } from "../../src/components/topology/tv5Store.js";

const KINDS = ["agent", "model", "tool", "compute_node", "run"];

describe("node shapes", () => {
  it("draws each kind, and any other one, in a shape of its own", () => {
    const shapes = [...KINDS, "something_else"].map(nodeShape);
    expect(new Set(shapes).size).toBe(shapes.length);
  });

  it("names the shapes of the kinds that are drawn, and only those", () => {
    expect(shapeLegend(["model", "agent", "model"])).toBe("Shapes: ball agent, cube model");
    expect(shapeLegend(["mystery"])).toBe("Shapes: pyramid other kind");
    expect(shapeLegend([])).toBe("");
  });
});

let container: HTMLDivElement;
let root: Root;

const json = (body: unknown) =>
  new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  useTV5Store.setState({ selectedWindowId: null, selectedNodeId: null });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url === "/api/stream-ticket") return json({ ticket: "one-time" });
      if (url.endsWith("/api/tv5/windows")) return json([{ windowId: "w1", timestamp: 1, tier: "fine" }]);
      return json({
        positions: { a: [0, 0, 0], t: [1, 1, 1] },
        node_types: { a: "agent", t: "tool" },
        edges: [],
      });
    }),
  );
  vi.stubGlobal("WebSocket", class { send(): void {} close(): void {} });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

describe("TV5Panel", () => {
  it("says which shape is which kind, and the kind of the selected node", async () => {
    await act(async () => { root.render(<TV5Panel token="t" />); });
    await vi.waitFor(() => expect(container.textContent).toContain("Shapes: ball agent, diamond tool"));

    await act(async () => { useTV5Store.getState().setSelectedNode("t"); });
    expect(container.textContent).toContain("Selected: t (tool)");
  });
});
