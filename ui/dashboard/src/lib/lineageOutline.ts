/**
 * Text and keyboard alternatives to the lineage graph (issue #274): an outline (ARIA tree)
 * of the drawn neighbourhood, a path between two nodes explained in words, and the
 * "showing N of M nodes" line.
 *
 * Pure functions only — no React — so the wording and the traversal are unit-testable.
 *
 * Every sentence here reports an edge exactly as it was recorded: `source → edge_type →
 * target`. Walking an edge against its recorded direction is said explicitly, and nothing
 * here turns an association into a cause.
 */
import { splitNodeId, type ScopeEdge } from './lineageScope';

/** One relationship of a node, seen from that node. */
export interface Relation {
  edge: ScopeEdge;
  /** The node at the other end. */
  other: string;
  /** `out`: this node is the edge's source. `in`: this node is its target. */
  direction: 'out' | 'in';
}

/**
 * Node id -> its relationships over `edges`, outgoing first, then by relationship type and
 * the other node's id, so the same edges always list in the same order. A self-loop is
 * listed once, as outgoing.
 */
export function relationsOf(edges: readonly ScopeEdge[]): Map<string, Relation[]> {
  const rel = new Map<string, Relation[]>();
  const push = (id: string, r: Relation) => {
    const list = rel.get(id);
    if (list) list.push(r);
    else rel.set(id, [r]);
  };
  for (const e of edges) {
    push(e.source, { edge: e, other: e.target, direction: 'out' });
    if (e.source !== e.target) push(e.target, { edge: e, other: e.source, direction: 'in' });
  }
  for (const list of rel.values()) {
    list.sort((a, b) =>
      (a.direction === b.direction ? 0 : a.direction === 'out' ? -1 : 1)
      || a.edge.edge_type.localeCompare(b.edge.edge_type)
      || (a.other < b.other ? -1 : a.other > b.other ? 1 : 0)
      || (a.edge.edge_id < b.edge.edge_id ? -1 : a.edge.edge_id > b.edge.edge_id ? 1 : 0));
  }
  return rel;
}

/** `run:r1 → consumed → asset:a@1` — an edge as it was recorded. */
export function recordedEdge(e: ScopeEdge): string {
  return `${e.source} → ${e.edge_type} → ${e.target}`;
}

/** How a relation reads from the node it belongs to. */
export function relationPhrase(r: Relation): string {
  return r.direction === 'out'
    ? `outgoing ${r.edge.edge_type} edge to ${r.other}`
    : `incoming ${r.edge.edge_type} edge from ${r.other}`;
}

/** The kind half of a node id, or "node" for a bare id. */
export function kindOf(id: string): string {
  return splitNodeId(id).kind || 'node';
}

/**
 * The words of one outline item: `head` is kind and id; `details` say whether it is the
 * scope focus, how it was reached (the edge from its parent item, as recorded), its hop
 * distance from the scope, and whether it repeats a node higher in the same branch.
 */
export function outlineItemParts(opts: {
  nodeId: string;
  /** The relation from the parent item to this one; absent for a top-level item. */
  via?: Relation;
  /** Hop distance from the scope focus. */
  hop?: number;
  isFocus?: boolean;
  /** True when this node already appears higher up the same branch. */
  repeated?: boolean;
}): { head: string; details: string[] } {
  const { nodeId, via, hop, isFocus, repeated } = opts;
  const details: string[] = [];
  if (isFocus) details.push('scope focus');
  // `via` is read from the parent item, so `out` means the parent is the recorded source.
  if (via) details.push(`${via.direction === 'out' ? 'target' : 'source'} of ${recordedEdge(via.edge)}`);
  if (hop !== undefined && !isFocus) details.push(`${hop} hop${hop === 1 ? '' : 's'} from scope`);
  if (repeated) details.push('already shown higher in this branch');
  return { head: `${kindOf(nodeId)} ${splitNodeId(nodeId).ref}`, details };
}

/** The accessible name of one outline item: `head, detail, detail`. */
export function outlineItemLabel(opts: Parameters<typeof outlineItemParts>[0]): string {
  const { head, details } = outlineItemParts(opts);
  return [head, ...details].join(', ');
}

/** One step of a path: walk `edge` from `from` to `to`. */
export interface PathStep {
  edge: ScopeEdge;
  from: string;
  to: string;
  /** True when the walk follows the recorded direction (from is the edge's source). */
  forward: boolean;
}

/** Which edges a path may walk: `out` follows recorded direction, `in` walks against it. */
export type PathWalk = 'out' | 'in' | 'any';

/**
 * The shortest path from `from` to `to` over `edges`. `walk` restricts the steps: `out` only
 * follows edges in their recorded direction (source to target), `in` only walks them backwards,
 * `any` ignores direction for reachability but keeps it in every step. Deterministic:
 * neighbours are tried in `relationsOf` order. Returns `[]` when `from === to` and `null`
 * when no such path exists.
 */
export function findPath(edges: readonly ScopeEdge[], from: string, to: string, walk: PathWalk = 'any'): PathStep[] | null {
  if (from === to) return [];
  const rel = relationsOf(edges);
  if (!rel.has(from) || !rel.has(to)) return null;
  const prev = new Map<string, PathStep>();
  const seen = new Set<string>([from]);
  let frontier = [from];
  while (frontier.length > 0) {
    const next: string[] = [];
    for (const cur of frontier) {
      for (const r of rel.get(cur) ?? []) {
        if (walk !== 'any' && r.direction !== walk) continue;
        if (seen.has(r.other)) continue;
        seen.add(r.other);
        prev.set(r.other, { edge: r.edge, from: cur, to: r.other, forward: r.direction === 'out' });
        if (r.other === to) {
          const steps: PathStep[] = [];
          for (let at = to; at !== from;) {
            const s = prev.get(at)!;
            steps.unshift(s);
            at = s.from;
          }
          return steps;
        }
        next.push(r.other);
      }
    }
    frontier = next;
  }
  return null;
}

/** A path and the walk that found it. */
export interface ExplainedPath {
  steps: PathStep[];
  /**
   * `out`: every edge followed in its recorded direction (the provenance walk); `in`: every
   * edge walked against it (the blast-radius walk); `mixed`: no one-direction path exists.
   */
  walk: 'out' | 'in' | 'mixed';
}

/**
 * The path the hop count agrees with. A scope's hop distance is the shorter of the provenance
 * walk (edges followed source to target) and the blast-radius walk (target to source), never
 * a walk that changes direction (`lineageScope.neighbourhood`). So try those two first and
 * take the shorter (provenance on a tie); only when neither reaches `to`, fall back to the
 * shortest path in either direction, and say so.
 */
export function explainPath(edges: readonly ScopeEdge[], from: string, to: string): ExplainedPath | null {
  const out = findPath(edges, from, to, 'out');
  const inn = findPath(edges, from, to, 'in');
  if (out && (!inn || out.length <= inn.length)) return { steps: out, walk: 'out' };
  if (inn) return { steps: inn, walk: 'in' };
  const any = findPath(edges, from, to, 'any');
  return any ? { steps: any, walk: 'mixed' } : null;
}

/** One sentence per step, each naming the edge as recorded. */
export function pathSentences(steps: readonly PathStep[]): string[] {
  return steps.map((s) =>
    `From ${s.from} to ${s.to} along ${recordedEdge(s.edge)}${s.forward ? '' : ' (walked against its recorded direction)'}.`);
}

/** The summary sentence for a path between two nodes, or for the lack of one. */
export function pathSummary(from: string, to: string, path: ExplainedPath | null): string {
  if (path === null) return `No path connects ${from} and ${to} in the drawn edges of this neighbourhood.`;
  const { steps, walk } = path;
  if (steps.length === 0) return `${from} is the scope focus itself.`;
  const n = `${steps.length} edge${steps.length === 1 ? '' : 's'}`;
  if (walk === 'out') {
    return `${to} is ${n} from ${from}, following every edge in its recorded direction (the provenance walk the hop count uses).`;
  }
  if (walk === 'in') {
    return `${to} is ${n} from ${from}, walking every edge against its recorded direction (the blast-radius walk the hop count uses).`;
  }
  const against = steps.filter((s) => !s.forward).length;
  return `No path from ${from} to ${to} keeps one direction throughout. The shortest path is ${n} and mixes directions `
    + `(${against} of ${steps.length} walked against the recorded direction), so its length can differ from the hop count.`;
}

/**
 * "Showing N of M nodes" for the entity level. `shown` and `total` are node counts for the
 * current view; `scope` names the focus and depth when the view is scoped.
 */
export function shownSummary(opts: {
  shown: number;
  total: number;
  scope?: { focus: string; depth: number } | null;
  kindFilter?: string;
}): string {
  const { shown, total, scope, kindFilter } = opts;
  const noun = `node${total === 1 ? '' : 's'}`;
  const where = [
    scope ? `in the neighbourhood of ${scope.focus} (depth ${scope.depth})` : 'in the loaded edges',
    kindFilter ? `touching ${kindFilter} nodes` : '',
  ].filter(Boolean).join(', ');
  if (shown >= total) return `Showing all ${total} ${noun} ${where}.`;
  return `Showing ${shown} of ${total} ${noun} ${where}; ${total - shown} not shown.`;
}
