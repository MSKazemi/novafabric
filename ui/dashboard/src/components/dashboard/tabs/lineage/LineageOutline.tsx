/**
 * Outline view of the lineage explorer (#274): the drawn nodes as an ARIA tree a keyboard
 * and a screen reader can walk, following the WAI-ARIA tree pattern.
 *
 * - Scoped, the tree has one root, the scope focus, opened one level. Unscoped, every drawn
 *   node is a root, in the explorer's priority order.
 * - An item's children are its relationships among the drawn edges, outgoing first. Each
 *   child names its kind, id, the edge as recorded (`source → type → target`) and, when
 *   scoped, its hop distance. A node already higher in the same branch is listed but not
 *   expandable, so a cycle cannot open forever.
 * - Keys: Up/Down move, Right opens or enters, Left closes or goes to the parent, Home/End
 *   jump, Enter or Space selects the node (the tab's breadcrumb follows, and the toolbar
 *   offers to scope to it). One item is in the Tab order (roving tabindex).
 * - The selection survives switching level or view: on mount the tree opens the branch that
 *   leads to the selected node and puts it in the Tab order. It never moves DOM focus on its
 *   own; only a key press inside the tree does. There is no animation.
 */
import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { explainPath, outlineItemParts, relationsOf, type Relation } from '../../../../lib/lineageOutline';
import { splitNodeId, type ScopeEdge } from '../../../../lib/lineageScope';
import { QUIET_TEXT_ON_TINT } from '../../../../lib/quietText';
import EmptyState from '../../../ui/EmptyState';

export interface LineageOutlineProps {
  /** Drawn node ids, in priority order. */
  nodeIds: readonly string[];
  /** Edges among the drawn nodes. */
  edges: readonly ScopeEdge[];
  focus: string | null;
  /** Hop distance from the focus, when scoped. */
  hops?: Map<string, number>;
  selected: string | null;
  onSelect: (id: string) => void;
}

interface Item {
  key: string;
  nodeId: string;
  level: number;
  parentKey: string | null;
  via?: Relation;
  repeated: boolean;
  expandable: boolean;
  posinset: number;
  setsize: number;
  children: Item[];
}

const ROOT = 'root';

function rootKey(id: string): string {
  return `${ROOT}\u0000${id}`;
}

function childKey(parent: string, r: Relation): string {
  return `${parent}\u0000${r.edge.edge_id}\u0000${r.direction}`;
}

/** Build the visible part of the tree: children only under expanded items. */
function buildTree(
  roots: readonly string[],
  rel: Map<string, Relation[]>,
  expanded: ReadonlySet<string>,
): Item[] {
  const make = (
    nodeId: string,
    key: string,
    level: number,
    parentKey: string | null,
    ancestors: ReadonlySet<string>,
    pos: number,
    size: number,
    via?: Relation,
  ): Item => {
    const repeated = ancestors.has(nodeId);
    const relations = rel.get(nodeId) ?? [];
    const expandable = !repeated && relations.length > 0;
    const item: Item = { key, nodeId, level, parentKey, via, repeated, expandable, posinset: pos, setsize: size, children: [] };
    if (expandable && expanded.has(key)) {
      const next = new Set(ancestors).add(nodeId);
      item.children = relations.map((r, i) =>
        make(r.other, childKey(key, r), level + 1, key, next, i + 1, relations.length, r));
    }
    return item;
  };
  return roots.map((id, i) => make(id, rootKey(id), 1, null, new Set(), i + 1, roots.length));
}

function flatten(items: Item[], out: Item[] = []): Item[] {
  for (const it of items) {
    out.push(it);
    flatten(it.children, out);
  }
  return out;
}

/** The item keys to open so that `target` is visible under `root` along `path`. */
function keysAlongPath(root: string, path: ReturnType<typeof explainPath>): { open: string[]; leaf: string } | null {
  if (!path) return null;
  let key = rootKey(root);
  const open: string[] = [];
  for (const step of path.steps) {
    open.push(key);
    key = childKey(key, { edge: step.edge, other: step.to, direction: step.forward ? 'out' : 'in' });
  }
  return { open, leaf: key };
}

export default function LineageOutline({ nodeIds, edges, focus, hops, selected, onSelect }: LineageOutlineProps) {
  const rel = useMemo(() => relationsOf(edges), [edges]);
  const roots = useMemo(
    () => (focus ? (nodeIds.includes(focus) ? [focus] : []) : [...nodeIds]),
    [focus, nodeIds],
  );

  // Initial state: scoped, the focus is open one level; the selected node's branch is open
  // and the selected item holds the Tab stop, so a level or view change keeps the place.
  const initial = useMemo(() => {
    const open = new Set<string>();
    if (focus && roots.length === 1) open.add(rootKey(focus));
    let active: string | null = null;
    if (selected) {
      if (roots.includes(selected)) active = rootKey(selected);
      else if (focus && roots.length === 1) {
        const along = keysAlongPath(focus, explainPath(edges, focus, selected));
        if (along) {
          for (const k of along.open) open.add(k);
          active = along.leaf;
        }
      }
    }
    return { open, active };
    // Only on mount: later changes come from the user.
  }, []);

  const [expanded, setExpanded] = useState<Set<string>>(initial.open);
  const [activeKey, setActiveKey] = useState<string | null>(initial.active);
  const [announcement, setAnnouncement] = useState('');
  const announceTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(announceTimer.current), []);
  // Clear, then set on the next tick: the same sentence twice in a row is still announced.
  const announce = useCallback((msg: string) => {
    clearTimeout(announceTimer.current);
    setAnnouncement('');
    announceTimer.current = setTimeout(() => setAnnouncement(msg), 50);
  }, []);
  const focusOnRender = useRef(false);
  const itemRefs = useRef(new Map<string, HTMLLIElement>());
  const labelPrefix = useId();

  const tree = useMemo(() => buildTree(roots, rel, expanded), [roots, rel, expanded]);
  const visible = useMemo(() => flatten(tree), [tree]);
  const byKey = useMemo(() => new Map(visible.map((it) => [it.key, it])), [visible]);
  const indexOf = useMemo(() => new Map(visible.map((it, i) => [it.key, i])), [visible]);
  // A stale active key (scope or edges changed) falls back to the first item.
  const tabStop = activeKey && byKey.has(activeKey) ? activeKey : visible[0]?.key ?? null;

  useEffect(() => {
    if (!focusOnRender.current || !tabStop) return;
    focusOnRender.current = false;
    itemRefs.current.get(tabStop)?.focus();
  }, [tabStop]);

  const moveTo = useCallback((key: string | undefined | null) => {
    if (!key) return;
    if (key === tabStop) {
      // Same key (e.g. Home on the first item): the effect would not fire, so focus directly.
      itemRefs.current.get(key)?.focus();
      return;
    }
    focusOnRender.current = true;
    setActiveKey(key);
  }, [tabStop]);

  const setOpen = useCallback((it: Item, open: boolean) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (open) next.add(it.key);
      else next.delete(it.key);
      return next;
    });
    // Closing a branch that holds the Tab stop moves the stop to the branch itself.
    if (!open) setActiveKey((k) => (k && k.startsWith(`${it.key}\u0000`) ? it.key : k));
    // The expanded state itself is announced by the screen reader (aria-expanded); only the
    // number of children is news.
    if (open) {
      const n = (rel.get(it.nodeId) ?? []).length;
      announce(`${n} relationship${n === 1 ? '' : 's'} among the drawn edges.`);
    }
  }, [rel, announce]);

  // Selection is announced by the screen reader from aria-selected; nothing extra here.
  const select = useCallback((it: Item) => onSelect(it.nodeId), [onSelect]);

  const onKeyDown = useCallback((e: KeyboardEvent<HTMLUListElement>) => {
    const cur = tabStop ? byKey.get(tabStop) : undefined;
    if (!cur) return;
    const idx = indexOf.get(cur.key) ?? 0;
    let handled = true;
    switch (e.key) {
      case 'ArrowDown': moveTo(visible[idx + 1]?.key); break;
      case 'ArrowUp': moveTo(visible[idx - 1]?.key); break;
      case 'Home': moveTo(visible[0]?.key); break;
      case 'End': moveTo(visible[visible.length - 1]?.key); break;
      case 'ArrowRight':
        if (cur.expandable && !expanded.has(cur.key)) setOpen(cur, true);
        else if (cur.children.length > 0) moveTo(cur.children[0].key);
        break;
      case 'ArrowLeft':
        if (cur.expandable && expanded.has(cur.key)) setOpen(cur, false);
        else moveTo(cur.parentKey);
        break;
      case 'Enter':
      case ' ':
        select(cur);
        break;
      default:
        handled = false;
    }
    if (handled) {
      e.preventDefault();
      e.stopPropagation();
    }
  }, [tabStop, byKey, indexOf, visible, expanded, moveTo, setOpen, select]);

  if (roots.length === 0) {
    return (
      <EmptyState variant="line" message={focus ? `The scope focus ${focus} is not among the drawn nodes, so the outline is empty.` : 'No lineage edges to outline.'} className="rounded border border-[var(--color-border)] bg-[var(--color-bg-raised)] px-3 py-2" />
    );
  }

  const selectedHidden = selected !== null && !visible.some((it) => it.nodeId === selected);

  const renderItem = (it: Item) => {
    const labelId = `${labelPrefix}-${indexOf.get(it.key)}`;
    const isSel = it.nodeId === selected;
    const open = it.expandable && expanded.has(it.key);
    const { kind, ref } = splitNodeId(it.nodeId);
    const { details } = outlineItemParts({
      nodeId: it.nodeId,
      via: it.via,
      hop: hops?.get(it.nodeId),
      isFocus: it.nodeId === focus,
      repeated: it.repeated,
    });
    return (
      <li
        key={it.key}
        ref={(el) => { if (el) itemRefs.current.set(it.key, el); else itemRefs.current.delete(it.key); }}
        role="treeitem"
        aria-labelledby={labelId}
        aria-level={it.level}
        aria-posinset={it.posinset}
        aria-setsize={it.setsize}
        aria-selected={isSel}
        aria-expanded={it.expandable ? open : undefined}
        tabIndex={it.key === tabStop ? 0 : -1}
        data-node-id={it.nodeId}
        onClick={(e) => {
          e.stopPropagation();
          setActiveKey(it.key);
          select(it);
        }}
        className="outline-none focus-visible:[&>div]:outline focus-visible:[&>div]:outline-2 focus-visible:[&>div]:outline-[var(--color-accent)]"
      >
        <div
          className={`flex items-center gap-1 rounded px-1 py-1 cursor-pointer ${isSel ? `${QUIET_TEXT_ON_TINT} bg-[color-mix(in_oklab,var(--color-accent)_12%,transparent)]` : 'hover:bg-[var(--color-bg-sunken)]'}`}
          style={{ paddingLeft: `${(it.level - 1) * 1.25 + 0.375}rem` }}
        >
          <span
            aria-hidden="true"
            data-testid={it.expandable ? 'lineage-outline-toggle' : undefined}
            // A 24 x 24 px hit area (WCAG 2.5.8), centred on the 12 px marker.
            className="-my-1 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded font-mono text-[var(--color-text-faint)] hover:bg-[var(--color-bg-sunken)]"
            onClick={(e) => {
              if (!it.expandable) return;
              e.stopPropagation();
              setActiveKey(it.key);
              setOpen(it, !open);
            }}
          >
            {it.expandable ? (open ? '▾' : '▸') : '·'}
          </span>
          <span id={labelId} className="text-xs break-all">
            <span className="font-mono text-[var(--color-text-faint)]">{kind || 'node'}</span>{' '}
            <span className="font-mono text-[var(--color-text)]">{ref}</span>
            {details.map((d) => (
              <span key={d} className="text-[var(--color-text-muted)]">
                <span className="sr-only">,</span>{' '}<span aria-hidden="true" className="mr-1.5 text-[var(--color-text-faint)]">·</span>{d}
              </span>
            ))}
          </span>
        </div>
        {open && it.children.length > 0 && (
          <ul role="group">{it.children.map(renderItem)}</ul>
        )}
      </li>
    );
  };

  return (
    <div className="space-y-2">
      <p id={`${labelPrefix}-help`} className="text-[11px] text-[var(--color-text-muted)]">
        Outline of the drawn nodes. Each item lists its relationships as they were recorded
        (<em>source → relationship → target</em>): associations, not causes. Arrow keys move and open
        items, <kbd>Enter</kbd> selects a node.
      </p>
      {selectedHidden && (
        <p className="text-[11px] text-[var(--color-text-faint)]">
          The selected node {selected} is not visible in the outline: it is not drawn at this bound, or its branch is closed.
        </p>
      )}
      <ul
        role="tree"
        aria-label={focus ? `Lineage outline around ${focus}` : 'Lineage outline'}
        aria-describedby={`${labelPrefix}-help`}
        onKeyDown={onKeyDown}
        className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-1.5 max-h-[32rem] overflow-y-auto"
      >
        {tree.map(renderItem)}
      </ul>
      <p role="status" aria-live="polite" className="sr-only" data-testid="lineage-outline-announcer">{announcement}</p>
    </div>
  );
}
