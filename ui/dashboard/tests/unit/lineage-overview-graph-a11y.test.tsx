/**
 * Lineage overview graph (#280, WCAG 1.1.1 and 2.4.3): the drawing has a text alternative,
 * and its nodes are not keyboard stops that do nothing (picking a kind is a mouse click on
 * the graph, or one of the "Show …" buttons / the Table view from the keyboard).
 *
 * React Flow needs a real layout engine, so it is replaced by a stand-in that records the
 * props the overview hands it.
 */
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const flowProps: Array<Record<string, unknown>> = [];
vi.mock('@xyflow/react', () => ({
  ReactFlow: (props: Record<string, unknown>) => {
    flowProps.push(props);
    return <div data-testid="react-flow-stub" />;
  },
  Background: () => null,
  BackgroundVariant: { Dots: 'dots' },
  MarkerType: { ArrowClosed: 'arrowclosed' },
  Position: { Left: 'left', Right: 'right' },
}));

import LineageOverviewGraph, { overviewLabel } from '@/components/dashboard/tabs/lineage/LineageOverviewGraph';
import type { ClusterEdge, KindCluster } from '@/lib/lineageScope';

const clusters: KindCluster[] = [{ kind: 'run', count: 3 }, { kind: 'asset', count: 1 }];
const links: ClusterEdge[] = [{ sourceKind: 'run', edgeType: 'consumed', targetKind: 'asset', count: 3 }];

beforeEach(() => { flowProps.length = 0; });

describe('LineageOverviewGraph accessibility', () => {
  it('is one image whose name summarises the kinds and points to the keyboard alternatives', () => {
    render(<LineageOverviewGraph clusters={clusters} links={links} onPick={() => {}} />);
    const img = screen.getByRole('img');
    expect(img).toHaveAccessibleName(
      'Overview graph of 2 node kinds (3 runs, 1 asset) and 1 relationship type. '
      + 'The buttons below and the Table view hold the same information.',
    );
  });

  it('keeps nodes and edges out of the tab order', () => {
    render(<LineageOverviewGraph clusters={clusters} links={links} onPick={() => {}} />);
    const props = flowProps[flowProps.length - 1];
    expect(props.nodesFocusable).toBe(false);
    expect(props.edgesFocusable).toBe(false);
  });

  it('still picks a kind on a mouse click', () => {
    const onPick = vi.fn();
    render(<LineageOverviewGraph clusters={clusters} links={links} onPick={onPick} />);
    const props = flowProps[flowProps.length - 1] as { onNodeClick: (e: unknown, n: { id: string }) => void };
    props.onNodeClick({}, { id: 'run' });
    expect(onPick).toHaveBeenCalledWith('run');
  });

  it('labels an empty overview without a dangling list', () => {
    expect(overviewLabel([], [])).toBe(
      'Overview graph of 0 node kinds and 0 relationship types. The buttons below and the Table view hold the same information.',
    );
  });
});
