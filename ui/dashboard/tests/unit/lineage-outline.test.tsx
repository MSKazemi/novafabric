/**
 * Lineage outline (#274): a keyboard-walkable ARIA tree of the drawn neighbourhood that
 * announces node kind, edge relationship and direction; the path between the scope and the
 * selected node in words; and the "showing N of M nodes" line.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { LineageEdgeRecord } from '@/lib/fixtures';
import { neighbourhood } from '@/lib/lineageScope';
import {
  explainPath,
  findPath,
  outlineItemLabel,
  pathSentences,
  pathSummary,
  relationsOf,
  shownSummary,
} from '@/lib/lineageOutline';

vi.mock('@/lib/api', () => ({
  api: {
    provenance: async (ref: string, depth?: number) => ({ ref, depth: depth ?? 5, ancestors: [] }),
    blastRadius: async (ref: string, depth?: number) => ({ ref, depth: depth ?? 5, descendants: [] }),
    getRun: async (id: string) => ({ run_id: id, model_calls: [], tool_calls: [] }),
  },
  ServeApiError: class ServeApiError extends Error {},
}));
vi.mock('@/components/lineage/LineageGraph', () => ({
  default: () => <div data-testid="lineage-graph" />,
}));
vi.mock('@/components/dashboard/tabs/lineage/LineageOverviewGraph', () => ({
  default: () => <div data-testid="overview-graph" />,
  plural: (kind: string, n: number) => `${n} ${kind}${n === 1 ? '' : 's'}`,
}));

import LineageExplorer from '@/components/dashboard/tabs/lineage/LineageExplorer';

const edge = (id: string, source: string, edge_type: LineageEdgeRecord['edge_type'], target: string): LineageEdgeRecord => ({
  edge_id: id, source, target, edge_type, capsule_run_id: 'r1', confidence: 'observed', created_at: '2026-01-01T00:00:00Z', direction: 'source_to_target',
});

// r1 and r2 consumed a@1; r3 was replayed from r1 and r4 from r3.
const SMALL = [
  edge('e1', 'run:r1', 'consumed', 'asset:a@1'),
  edge('e2', 'run:r2', 'consumed', 'asset:a@1'),
  edge('e3', 'run:r3', 'replayed_from', 'run:r1'),
  edge('e4', 'run:r4', 'replayed_from', 'run:r3'),
];
const BIG = Array.from({ length: 200 }, (_, i) => edge(`b${i}`, `run:r${String(i).padStart(3, '0')}`, 'consumed', 'asset:hub@1'));

function setUrl(qs: string) {
  window.history.replaceState({}, '', `/dashboard${qs ? `?${qs}` : ''}`);
}

function renderExplorer(edges: LineageEdgeRecord[], onNodeSelect = vi.fn()) {
  render(<LineageExplorer edges={edges} assets={[]} loadedCount={edges.length} truncated={false} filtered={false} onNodeSelect={onNodeSelect} />);
  return onNodeSelect;
}

const tree = () => screen.getByRole('tree');
const items = () => within(tree()).getAllByRole('treeitem');
const active = () => items().find((el) => el.tabIndex === 0)!;
const key = (k: string) => fireEvent.keyDown(document.activeElement ?? tree(), { key: k });

beforeEach(() => setUrl(''));

describe('pure helpers', () => {
  it('lists outgoing relations before incoming ones, deterministically', () => {
    const rel = relationsOf(SMALL).get('run:r1')!;
    expect(rel.map((r) => `${r.direction}:${r.edge.edge_type}:${r.other}`)).toEqual([
      'out:consumed:asset:a@1',
      'in:replayed_from:run:r3',
    ]);
  });

  it('names kind, the edge as recorded and the hop distance in an item label', () => {
    const via = relationsOf(SMALL).get('run:r1')!.find((r) => r.other === 'run:r3')!;
    expect(outlineItemLabel({ nodeId: 'run:r3', via, hop: 1 }))
      .toBe('run r3, source of run:r3 → replayed_from → run:r1, 1 hop from scope');
    expect(outlineItemLabel({ nodeId: 'run:r1', isFocus: true, hop: 0 })).toBe('run r1, scope focus');
  });

  it('falls back to a mixed-direction path only when no one-direction path exists, and says so', () => {
    const path = explainPath(SMALL, 'run:r2', 'run:r1')!;
    expect(path.walk).toBe('mixed');
    expect(path.steps.map((s) => s.edge.edge_id)).toEqual(['e2', 'e1']);
    expect(path.steps.map((s) => s.forward)).toEqual([true, false]);
    expect(pathSentences(path.steps)).toEqual([
      'From run:r2 to asset:a@1 along run:r2 → consumed → asset:a@1.',
      'From asset:a@1 to run:r1 along run:r1 → consumed → asset:a@1 (walked against its recorded direction).',
    ]);
    expect(pathSummary('run:r2', 'run:r1', path)).toBe(
      'No path from run:r2 to run:r1 keeps one direction throughout. The shortest path is 2 edges and mixes directions '
      + '(1 of 2 walked against the recorded direction), so its length can differ from the hop count.',
    );
  });

  it('walks against the recorded direction throughout when that is the blast-radius walk', () => {
    const path = explainPath(SMALL, 'asset:a@1', 'run:r4')!;
    expect(path.walk).toBe('in');
    expect(path.steps.map((s) => s.edge.edge_id)).toEqual(['e1', 'e3', 'e4']);
    expect(pathSummary('asset:a@1', 'run:r4', path)).toBe(
      'run:r4 is 3 edges from asset:a@1, walking every edge against its recorded direction (the blast-radius walk the hop count uses).',
    );
  });

  it('agrees with the hop count when a shorter path would change direction', () => {
    // f -> a -> b -> x and x -> a: the undirected shortest path f-a-x is 2 edges, but the
    // neighbourhood reaches x in 3 hops along the recorded direction. The panel must say 3.
    const loop = [
      edge('l1', 'run:f', 'consumed', 'asset:a'),
      edge('l2', 'asset:a', 'derived_from', 'asset:b'),
      edge('l3', 'asset:b', 'derived_from', 'asset:x'),
      edge('l4', 'asset:x', 'derived_from', 'asset:a'),
    ];
    expect(neighbourhood(loop, 'run:f', 3).hops.get('asset:x')).toBe(3);
    expect(findPath(loop, 'run:f', 'asset:x')).toHaveLength(2);
    const path = explainPath(loop, 'run:f', 'asset:x')!;
    expect(path.walk).toBe('out');
    expect(path.steps.map((s) => s.edge.edge_id)).toEqual(['l1', 'l2', 'l3']);
    expect(pathSummary('run:f', 'asset:x', path)).toBe(
      'asset:x is 3 edges from run:f, following every edge in its recorded direction (the provenance walk the hop count uses).',
    );
  });

  it('reports no path rather than inventing one', () => {
    expect(findPath(SMALL, 'run:r1', 'run:ghost')).toBeNull();
    expect(findPath([edge('x', 'run:a', 'consumed', 'asset:x'), edge('y', 'run:b', 'consumed', 'asset:y')], 'run:a', 'run:b')).toBeNull();
    expect(explainPath(SMALL, 'run:r1', 'run:ghost')).toBeNull();
    expect(pathSummary('run:a', 'run:b', null)).toMatch(/^No path connects run:a and run:b/);
    expect(findPath(SMALL, 'run:r1', 'run:r1')).toEqual([]);
  });

  it('says how many nodes are shown of how many, and where', () => {
    expect(shownSummary({ shown: 60, total: 201 })).toBe('Showing 60 of 201 nodes in the loaded edges; 141 not shown.');
    expect(shownSummary({ shown: 4, total: 4, scope: { focus: 'run:r1', depth: 2 } }))
      .toBe('Showing all 4 nodes in the neighbourhood of run:r1 (depth 2).');
    expect(shownSummary({ shown: 1, total: 1, kindFilter: 'run' })).toBe('Showing all 1 node in the loaded edges, touching run nodes.');
  });
});

describe('outline view', () => {
  it('is offered as a view and kept in the URL', () => {
    renderExplorer(SMALL);
    fireEvent.click(screen.getByRole('button', { name: 'Outline' }));
    expect(new URLSearchParams(window.location.search).get('lineage_view')).toBe('outline');
    expect(screen.getByRole('tree', { name: 'Lineage outline' })).toBeInTheDocument();
  });

  it('roots a scoped outline at the focus, open one level, with kind, relationship and direction in each name', () => {
    setUrl('lineage_focus=run:r1&lineage_depth=1&lineage_view=outline');
    renderExplorer(SMALL);
    expect(screen.getByRole('tree', { name: 'Lineage outline around run:r1' })).toBeInTheDocument();
    const [root, ...children] = items();
    expect(root).toHaveAccessibleName('run r1, scope focus');
    expect(root).toHaveAttribute('aria-expanded', 'true');
    expect(root).toHaveAttribute('aria-level', '1');
    expect(children.map((c) => c.getAttribute('aria-level'))).toEqual(['2', '2']);
    expect(children[0]).toHaveAccessibleName('asset a@1, target of run:r1 → consumed → asset:a@1, 1 hop from scope');
    expect(children[1]).toHaveAccessibleName('run r3, source of run:r3 → replayed_from → run:r1, 1 hop from scope');
    expect(children[0]).toHaveAttribute('aria-posinset', '1');
    expect(children[0]).toHaveAttribute('aria-setsize', '2');
    // r2 only shares an asset with r1: not in the neighbourhood, not in the outline.
    expect(items().some((el) => el.dataset.nodeId === 'run:r2')).toBe(false);
  });

  it('has exactly one item in the Tab order and walks with the arrow keys', () => {
    setUrl('lineage_focus=run:r1&lineage_depth=2&lineage_view=outline');
    renderExplorer(SMALL);
    expect(items().filter((el) => el.tabIndex === 0)).toHaveLength(1);
    active().focus();
    key('ArrowDown');
    expect(document.activeElement).toBe(active());
    expect(active().dataset.nodeId).toBe('asset:a@1');
    key('ArrowDown');
    expect(active().dataset.nodeId).toBe('run:r3');
    expect(active()).toHaveAttribute('aria-expanded', 'false');
    // Right opens, Right again enters the first child (outgoing first: back to r1).
    key('ArrowRight');
    expect(active()).toHaveAttribute('aria-expanded', 'true');
    key('ArrowRight');
    expect(document.activeElement).toBe(active());
    expect(active().dataset.nodeId).toBe('run:r1');
    expect(active()).toHaveAttribute('aria-level', '3');
    key('ArrowDown');
    expect(active()).toHaveAccessibleName('run r4, source of run:r4 → replayed_from → run:r3, 2 hops from scope');
    key('ArrowUp');
    // Left goes to the parent, Left again closes it.
    key('ArrowLeft');
    expect(active().dataset.nodeId).toBe('run:r3');
    key('ArrowLeft');
    expect(active()).toHaveAttribute('aria-expanded', 'false');
    key('Home');
    expect(active().dataset.nodeId).toBe('run:r1');
    key('End');
    expect(active().dataset.nodeId).toBe('run:r3');
  });

  it('lists a node already higher in the branch but never opens it again', () => {
    setUrl('lineage_focus=run:r1&lineage_depth=2&lineage_view=outline');
    renderExplorer(SMALL);
    active().focus();
    key('ArrowDown'); // asset:a@1
    key('ArrowRight'); // open: its only drawn relation leads back to run:r1
    key('ArrowRight');
    expect(active().dataset.nodeId).toBe('run:r1');
    expect(active()).not.toHaveAttribute('aria-expanded');
    expect(active()).toHaveAccessibleName(/already shown higher in this branch/);
  });

  it('selects with Enter, announces it and tells the tab', () => {
    setUrl('lineage_focus=run:r1&lineage_view=outline');
    const onNodeSelect = renderExplorer(SMALL);
    active().focus();
    key('ArrowDown');
    key('Enter');
    expect(onNodeSelect).toHaveBeenLastCalledWith(expect.objectContaining({ id: 'asset:a@1' }));
    expect(active()).toHaveAttribute('aria-selected', 'true');
    // aria-selected carries the selection; the live region does not repeat it.
    expect(screen.getByTestId('lineage-outline-announcer')).toHaveTextContent('');
    // The toolbar then offers to scope to it.
    expect(screen.getByRole('button', { name: 'Scope to selected node' })).toBeInTheDocument();
  });

  it('announces how many relationships an opened item has', async () => {
    setUrl('lineage_focus=run:r1&lineage_depth=2&lineage_view=outline');
    renderExplorer(SMALL);
    active().focus();
    key('End'); // run:r3
    key('ArrowRight');
    const live = screen.getByTestId('lineage-outline-announcer');
    await waitFor(() => expect(live).toHaveTextContent('2 relationships among the drawn edges.'));
    // Closing says nothing extra (aria-expanded does); reopening announces the count again.
    key('ArrowLeft');
    key('ArrowRight');
    expect(live).toHaveTextContent('');
    await waitFor(() => expect(live).toHaveTextContent('2 relationships among the drawn edges.'));
  });

  it('keeps the selected node across a level change and reopens its branch', () => {
    setUrl('lineage_focus=run:r1&lineage_depth=2&lineage_view=outline');
    renderExplorer(SMALL);
    active().focus();
    key('End'); // run:r3
    key('ArrowRight');
    key('ArrowRight'); // run:r1 (repeated)
    key('ArrowDown'); // run:r4
    key('Enter');
    fireEvent.click(screen.getByRole('button', { name: 'Overview' }));
    expect(screen.queryByRole('tree')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Runs & assets' }));
    // Back at the entity level the outline reopens on the selected node, without stealing focus.
    expect(active().dataset.nodeId).toBe('run:r4');
    expect(active()).toHaveAttribute('aria-level', '3');
    expect(active()).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).not.toBe(active());
  });

  it('is unavailable at the overview level and says why', () => {
    setUrl('lineage_zoom=overview&lineage_view=outline');
    renderExplorer(SMALL);
    const btn = screen.getByRole('button', { name: 'Outline' });
    expect(btn).toBeDisabled();
    expect(btn).toHaveAccessibleDescription(/no outline/);
    // The level falls back to its table, which is shown pressed.
    expect(screen.getByRole('button', { name: 'Table' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('lists every drawn node as a root when unscoped, bounded like the table', () => {
    setUrl('lineage_view=outline');
    renderExplorer(BIG);
    expect(items()).toHaveLength(60);
    expect(items().every((el) => el.getAttribute('aria-level') === '1')).toBe(true);
  });
});

describe('path and truncation lines', () => {
  it('explains the path from the scope to the selected node in words', () => {
    setUrl('lineage_focus=run:r1&lineage_depth=2&lineage_view=outline');
    renderExplorer(SMALL);
    active().focus();
    key('End'); // run:r3
    key('ArrowRight');
    key('ArrowRight');
    key('ArrowDown'); // run:r4
    key('Enter');
    const path = screen.getByRole('region', { name: 'Path from run:r1 to run:r4' });
    expect(path).toHaveTextContent('run:r4 is 2 edges from run:r1, walking every edge against its recorded direction (the blast-radius walk the hop count uses).');
    const steps = within(path).getAllByRole('listitem').map((li) => li.textContent);
    expect(steps).toEqual([
      'From run:r1 to run:r3 along run:r3 → replayed_from → run:r1 (walked against its recorded direction).',
      'From run:r3 to run:r4 along run:r4 → replayed_from → run:r3 (walked against its recorded direction).',
    ]);
    expect(path).toHaveTextContent(/not a chain of causes/);
  });

  it('shows no path panel without a scope', () => {
    setUrl('lineage_view=outline');
    renderExplorer(SMALL);
    fireEvent.click(items()[0]);
    expect(screen.queryByTestId('lineage-path')).toBeNull();
  });

  it('says "showing N of M nodes" when the level is truncated, and "all" when it is not', () => {
    setUrl('lineage_view=table');
    renderExplorer(BIG);
    expect(screen.getByTestId('lineage-shown-summary')).toHaveTextContent('Showing 60 of 201 nodes in the loaded edges; 141 not shown.');
  });

  it('names the scope in the summary line', () => {
    setUrl('lineage_focus=run:r1&lineage_depth=1&lineage_view=outline');
    renderExplorer(SMALL);
    expect(screen.getByTestId('lineage-shown-summary')).toHaveTextContent('Showing all 3 nodes in the neighbourhood of run:r1 (depth 1).');
  });
});

describe('scope changes', () => {
  it('re-roots the outline at the new scope, opened one level', () => {
    setUrl('lineage_focus=run:r1&lineage_depth=1&lineage_view=outline');
    renderExplorer(SMALL);
    active().focus();
    key('End'); // run:r3
    key('Enter');
    fireEvent.click(screen.getByRole('button', { name: 'Scope to selected node' }));
    expect(screen.getByRole('tree', { name: 'Lineage outline around run:r3' })).toBeInTheDocument();
    expect(items()[0]).toHaveAttribute('aria-expanded', 'true');
    expect(items()[0]).toHaveAttribute('aria-selected', 'true');
  });
});

describe('path panel and hop count agree', () => {
  it('reports the same distance as the item label when a shorter path changes direction', () => {
    setUrl('lineage_focus=run:f&lineage_depth=3&lineage_view=outline');
    renderExplorer([
      edge('l1', 'run:f', 'consumed', 'asset:a'),
      edge('l2', 'asset:a', 'derived_from', 'asset:b'),
      edge('l3', 'asset:b', 'derived_from', 'asset:x'),
      edge('l4', 'asset:x', 'derived_from', 'asset:a'),
    ]);
    active().focus();
    key('ArrowDown'); // asset:a
    key('ArrowRight');
    key('ArrowRight'); // asset:b (outgoing first)
    key('ArrowDown'); // run:f (incoming consumed, repeated)
    key('ArrowDown'); // asset:x (incoming derived_from)
    expect(active().dataset.nodeId).toBe('asset:x');
    expect(active()).toHaveAccessibleName(/3 hops from scope/);
    key('Enter');
    expect(screen.getByRole('region', { name: 'Path from run:f to asset:x' })).toHaveTextContent(
      'asset:x is 3 edges from run:f, following every edge in its recorded direction',
    );
  });

  it('opens a branch from the 24 px toggle with the mouse', () => {
    setUrl('lineage_focus=run:r1&lineage_depth=2&lineage_view=outline');
    renderExplorer(SMALL);
    const r3 = items().find((el) => el.dataset.nodeId === 'run:r3')!;
    const toggle = within(r3).getByTestId('lineage-outline-toggle');
    expect(toggle.className).toMatch(/\bh-6\b/);
    expect(toggle.className).toMatch(/\bw-6\b/);
    fireEvent.click(toggle);
    expect(r3).toHaveAttribute('aria-expanded', 'true');
  });
});
