/**
 * SigmaRenderer — WebGL2 Sigma.js 4 wrapper with click-to-expand and
 * partial-graph refresh (OQ-03 resolved: partialGraph + skipIndexation).
 *
 * Readability features:
 *  - label declutter: only large nodes label by default; hovered/selected
 *    nodes always show their label (node reducer + forceLabel).
 *  - zoom controls: zoomIn / zoomOut / fit (used by on-screen +/-/Fit buttons).
 *  - layered layout swap: applyLayeredLayout()/restoreForceLayout() let the
 *    Call-graph view reuse this same renderer with dagre positions.
 */

import Sigma, { DEFAULT_STYLES } from "sigma";
import type { NodeDisplayData } from "sigma/types";
import type { GraphologyModel } from "../graph/model.js";
import { computeLayeredLayout } from "../graph/layoutDagre.js";
import { computeFitRatio } from "./fit.js";

export type NodeClickHandler = (clusterId: number | null, nodeId: string) => void;

// Below this on-screen size, labels are hidden unless the node is hovered or
// selected. Higher than the old default (8) so the full-graph view is legible.
const LABEL_SIZE_THRESHOLD = 14;

const DEFAULT_NODE_COLOR = "#6366f1";

/** False while the container takes no room on the page, as with `display: none`. */
function hasSize(container: HTMLElement): boolean {
  return container.offsetWidth > 0 && container.offsetHeight > 0;
}

/**
 * Sigma that is neither measured nor drawn while its container has no size.
 *
 * Every change of the graph, camera move and window resize ends in a render, which measures
 * the container and throws when it is 0 px wide. Not rendering then loses nothing: sigma
 * remembers what it has to reprocess, and the next render does it. (The setting
 * `allowInvalidContainer` would keep drawing, into a canvas of 1 px.)
 */
class SizedSigma extends Sigma {
  override scheduleRender(): this {
    return hasSize(this.getContainer()) ? super.scheduleRender() : this;
  }

  /** Without a size: note what changed, and leave the drawing to scheduleRender(). */
  override refresh(opts?: Parameters<Sigma["refresh"]>[0]): this {
    return super.refresh(hasSize(this.getContainer()) ? opts : { ...opts, schedule: true });
  }

  /** A frame that was already scheduled when the graph was hidden still comes: it keeps the
   *  last size. The constructor's own call must measure, or fail as before. */
  override resize(force?: boolean): this {
    const measured = this.getDimensions().width > 0;
    return measured && !hasSize(this.getContainer()) ? this : super.resize(force);
  }
}

export class SigmaRenderer {
  private _sigma: Sigma;
  private _model: GraphologyModel;
  private _onNodeClick: NodeClickHandler | null = null;
  private _hoveredNode: string | null = null;
  private _selectedNode: string | null = null;
  // Saved force/centroid positions, captured before switching to layered layout.
  private _savedLayout: Map<string, { x: number; y: number }> | null = null;
  private _container: HTMLElement;
  private _sizeObserver: ResizeObserver;
  // fit() was called while the graph was hidden: the size to fit it into is not known yet.
  private _fitWhenShown = false;

  constructor(container: HTMLElement, model: GraphologyModel) {
    this._model = model;
    this._container = container;
    // sigma 4: label settings live under `settings`; there are no per-type node programs
    // (every node is a circle by default, whatever its `type` attribute says); and the
    // default node colour is a style rule rather than the `defaultNodeColor` setting.
    this._sigma = new SizedSigma(model.graph, container, {
      settings: {
        renderEdgeLabels: false,
        labelRenderedSizeThreshold: LABEL_SIZE_THRESHOLD,
        // sigma 4 defaults to "positions": a node `size` is then in graph units and is
        // scaled by the pixels per unit, so a graph of one node (a degenerate bounding
        // box) draws it as large as the canvas. Our sizes (and fit(), and the label
        // threshold) are screen pixels, as they were in sigma 3.
        itemSizesReference: "screen",
      },
      styles: {
        nodes: {
          ...DEFAULT_STYLES.nodes,
          color: { attribute: "color", defaultValue: DEFAULT_NODE_COLOR },
        },
        edges: DEFAULT_STYLES.edges,
      },
      nodeReducer: (node, data) => this._reduceNode(node, data),
    });

    this._sigma.on("clickNode", ({ node }) => {
      this._selectedNode = node;
      const type = model.graph.getNodeAttribute(node, "type") as string | undefined;
      const clusterId = model.graph.getNodeAttribute(node, "cluster_id") as number | undefined;
      this._onNodeClick?.(type === "cluster" ? (clusterId ?? null) : null, node);
      this._sigma.refresh();
    });

    // Hover: highlight + force-show the label of the node under the cursor.
    this._sigma.on("enterNode", ({ node }) => {
      this._hoveredNode = node;
      this._sigma.refresh();
    });
    this._sigma.on("leaveNode", () => {
      this._hoveredNode = null;
      this._sigma.refresh();
    });

    // Disable double-click zoom on background; single background click zooms to fit.
    this._sigma.on("doubleClickStage", (e) => e.preventSigmaDefault());
    this._sigma.on("clickStage", () => {
      this._selectedNode = null;
      void this._sigma.getCamera().reset();
    });

    // Register refresh callback so model updates trigger redraws.
    model.setRefreshCallback((newNodeIds) => this._refresh(newNodeIds));

    // Draw what was skipped as soon as the graph is shown again, before the browser paints.
    this._sizeObserver = new ResizeObserver(() => this._onContainerSize());
    this._sizeObserver.observe(container);
  }

  setNodeClickHandler(handler: NodeClickHandler): void {
    this._onNodeClick = handler;
  }

  // ---- Zoom controls (wired to on-screen +/-/Fit buttons) ----

  zoomIn(): void {
    void this._sigma.getCamera().zoomIn({ duration: 200 });
  }

  zoomOut(): void {
    void this._sigma.getCamera().zoomOut({ duration: 200 });
  }

  /** Frame the whole graph, including node radii.
   *
   * `reset()` alone returns the camera to ratio 1, which frames the
   * normalised [0,1] coordinate space — but NOT the nodes drawn in it. Node
   * `size` is in screen pixels, so a large cluster sitting near the edge of
   * that space is drawn half outside the viewport and looks clipped (a
   * 106-agent cluster renders at ~82px radius). Zoom out by the largest node
   * radius, expressed as a fraction of the smaller viewport dimension, plus a
   * small margin so labels are not flush against the edge.
   */
  fit(): void {
    this._fitWhenShown = !hasSize(this._container);
    if (this._fitWhenShown) return;
    const camera = this._sigma.getCamera();
    const graph = this._model.graph;
    if (graph.order === 0) {
      void camera.reset({ duration: 300 });
      return;
    }

    let maxSize = 0;
    graph.forEachNode((_id, attrs) => {
      const size = (attrs.size as number) ?? 0;
      if (size > maxSize) maxSize = size;
    });

    const { width, height } = this._sigma.getDimensions();
    void camera.animate(
      { x: 0.5, y: 0.5, ratio: computeFitRatio(maxSize, width, height), angle: 0 },
      { duration: 300 },
    );
  }

  // ---- Layered (call-graph) layout swap ----

  /** Apply a dagre layered layout over the current graph, saving the prior
   *  positions so restoreForceLayout() can put them back. Applied again, it saves
   *  those of the nodes that arrived since. */
  applyLayeredLayout(): void {
    const g = this._model.graph;
    const saved = (this._savedLayout ??= new Map());
    g.forEachNode((id, attrs) => {
      if (saved.has(id)) return;
      saved.set(id, { x: (attrs.x as number) ?? 0, y: (attrs.y as number) ?? 0 });
    });
    const nodes = g.mapNodes((id, attrs) => ({ id, size: attrs.size as number }));
    const edges = g.mapEdges((_e, _a, source, target) => ({ source, target }));
    const pos = computeLayeredLayout(nodes, edges, { rankdir: "TB" });
    for (const [id, p] of pos) {
      if (g.hasNode(id)) {
        g.setNodeAttribute(id, "x", p.x);
        g.setNodeAttribute(id, "y", p.y);
      }
    }
    this._sigma.refresh();
    this.fit();
  }

  /** The graph was read again: the saved positions are of the graph that is gone, and a
   *  cluster of the new one can have the same id. */
  graphReplaced(): void {
    this._savedLayout = null;
  }

  /** Restore the force/centroid positions captured before applyLayeredLayout(). */
  restoreForceLayout(): void {
    if (!this._savedLayout) return;
    const g = this._model.graph;
    for (const [id, p] of this._savedLayout) {
      if (g.hasNode(id)) {
        g.setNodeAttribute(id, "x", p.x);
        g.setNodeAttribute(id, "y", p.y);
      }
    }
    this._savedLayout = null;
    this._sigma.refresh();
    this.fit();
  }

  destroy(): void {
    this._sizeObserver.disconnect();
    this._sigma.kill();
  }

  // ---- internals ----

  private _onContainerSize(): void {
    if (!hasSize(this._container)) return;
    // Nothing named to index again: only the measuring, what is pending, and the drawing.
    this._sigma.refresh({ partialGraph: {}, skipIndexation: true });
    if (this._fitWhenShown) this.fit();
  }

  private _reduceNode(node: string, data: NodeDisplayData): Partial<NodeDisplayData> {
    const shown = this._withKind(node, data);
    const isFocus = node === this._hoveredNode || node === this._selectedNode;
    if (isFocus) {
      // sigma 4 renamed `forceLabel` to `labelVisibility: "visible"`.
      return { ...shown, highlighted: true, labelVisibility: "visible", zIndex: 1 };
    }
    return shown;
  }

  /** An agent and a model differ by colour on the canvas: say which in the label too. */
  private _withKind(node: string, data: NodeDisplayData): NodeDisplayData {
    const kind = this._model.graph.getNodeAttribute(node, "type") as string | undefined;
    if ((kind !== "agent" && kind !== "model") || !data.label) return data;
    return { ...data, label: `${data.label} (${kind})` };
  }

  private _refresh(newNodeIds?: string[]): void {
    if (newNodeIds && newNodeIds.length > 0) {
      // OQ-03: partial refresh — only re-index the new nodes, skip full canvas redraw.
      this._sigma.refresh({
        partialGraph: { nodes: newNodeIds },
        skipIndexation: true,
      });
    } else {
      this._sigma.refresh();
    }
  }
}
