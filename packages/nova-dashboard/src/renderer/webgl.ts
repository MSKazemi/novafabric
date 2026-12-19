/**
 * Whether this browser can give the graph renderer a WebGL context.
 *
 * Sigma (the cluster and call-graph views) and the 3D view draw with WebGL. A
 * machine with no GPU driver, a blocklisted driver, or WebGL turned off gives
 * none, and the renderer then fails on its first GL call. Asking once, up front,
 * lets the page open on the views that need no WebGL instead of going blank.
 */
export function webglAvailable(doc: Document = document): boolean {
  try {
    const canvas = doc.createElement("canvas");
    return Boolean(canvas.getContext("webgl2") ?? canvas.getContext("webgl"));
  } catch {
    return false;
  }
}

/** The notice shown when the graph cannot be drawn. */
export const NO_WEBGL_NOTICE =
  "The graph views need WebGL, which this browser does not provide here (it may be turned off, " +
  "or the machine has no usable GPU driver). The table and treemap views work without it.";

/** Why a graph view's button is disabled. */
export const NO_WEBGL_TITLE = "This view needs WebGL, which this browser does not provide here";
