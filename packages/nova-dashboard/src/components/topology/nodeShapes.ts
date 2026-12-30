/**
 * The shape of each node kind in the 3D view: colour alone does not tell kinds apart.
 * The words are for the legend, which names the shapes of the kinds that are drawn.
 */

export type NodeShape = "sphere" | "box" | "octahedron" | "cone" | "torus" | "tetrahedron";

const KINDS: Record<string, { shape: NodeShape; words: string }> = {
  agent: { shape: "sphere", words: "ball agent" },
  model: { shape: "box", words: "cube model" },
  tool: { shape: "octahedron", words: "diamond tool" },
  compute_node: { shape: "cone", words: "cone machine" },
  run: { shape: "torus", words: "ring run" },
};

const OTHER = { shape: "tetrahedron", words: "pyramid other kind" } as const;

const entry = (kind: string): { shape: NodeShape; words: string } => KINDS[kind] ?? OTHER;

export function nodeShape(kind: string): NodeShape {
  return entry(kind).shape;
}

/** "Shapes: ball agent, cube model", in one fixed order; empty when nothing is drawn. */
export function shapeLegend(kinds: readonly string[]): string {
  const drawn = new Set(kinds.map((kind) => entry(kind).words));
  const words = [...Object.values(KINDS), OTHER].map((k) => k.words).filter((w) => drawn.has(w));
  return words.length > 0 ? `Shapes: ${words.join(", ")}` : "";
}
