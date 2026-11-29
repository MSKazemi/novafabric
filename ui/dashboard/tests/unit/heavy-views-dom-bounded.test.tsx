/**
 * Issue #261, first slice — the heavy views keep the DOM bounded on a large
 * synthetic fixture. Deterministic node counts, not timings.
 *
 * Each bound asserted here is one the code already has (none is new):
 * - Runs list: `RunList` virtualizes (TanStack Virtual, estimate 40 px,
 *   overscan 10) — 10,000 runs render a window of rows, not 10,000.
 * - Run explorer events: `EventInspector` renders `EVENT_PAGE` rows at a time,
 *   "Show N more" adds one page.
 * - Lineage table view: at most `ENTITY_NODE_BUDGET` nodes, "Show more" stops at
 *   `ENTITY_NODE_CEILING`, however many edges were loaded (5,000 is the largest
 *   load the Lineage tab offers).
 * - Alerts: the tab asks for 100 alerts and renders them through the virtualized
 *   `DataTable` (overscan 12), so even an oversized answer renders a window.
 *
 * jsdom lays nothing out: a virtualizer sees a 0-px scroller and renders no
 * rows at all, which would make a "bounded" assertion pass vacuously. The
 * element sizes are therefore stubbed, and every test also asserts that rows
 * DID render.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AlertRow, FullCapsule, RunSummary } from '@/lib/api';
import type { LineageEdgeRecord } from '@/lib/fixtures';

const alertsRecent = vi.fn();
vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    alertsRecent: (...a: unknown[]) => alertsRecent(...a),
    provenance: async (ref: string, depth?: number) => ({ ref, depth: depth ?? 5, ancestors: [] }),
    blastRadius: async (ref: string, depth?: number) => ({ ref, depth: depth ?? 5, descendants: [] }),
    getRun: async () => null,
  },
}));
// React Flow needs a real layout engine; the table view does not draw the graph.
vi.mock('@/components/lineage/LineageGraph', () => ({
  default: () => <div data-testid="lineage-graph" />,
}));
vi.mock('@/components/dashboard/tabs/lineage/LineageOverviewGraph', () => ({
  default: () => <div data-testid="overview-graph" />,
  plural: (kind: string, n: number) => `${n} ${kind}${n === 1 ? '' : 's'}`,
}));

import RunList from '@/components/dashboard/tabs/runs/RunList';
import EventInspector, { EVENT_PAGE } from '@/components/dashboard/tabs/runs/EventInspector';
import LineageExplorer from '@/components/dashboard/tabs/lineage/LineageExplorer';
import AlertsTab from '@/components/dashboard/tabs/AlertsTab';
import { ENTITY_NODE_BUDGET, ENTITY_NODE_CEILING, ENTITY_NODE_STEP } from '@/lib/lineageScope';

/** Scroller height every element reports, and the row height rows report. */
const VIEWPORT_PX = 600;
const ROW_PX = 40;

/** Upper bound for a TanStack window: rows that fit, plus overscan on both sides, plus one partial row. */
const windowBound = (viewport: number, rowPx: number, overscan: number) =>
  Math.ceil(viewport / rowPx) + 2 * overscan + 1;

beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(VIEWPORT_PX);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
  // RunList measures each row (measureElement reads offsetHeight).
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(ROW_PX);
  window.history.replaceState({}, '', '/dashboard');
});

afterEach(() => {
  vi.restoreAllMocks();
  alertsRecent.mockReset();
});

const T = (ms: number) => new Date(Date.UTC(2026, 10, 27, 10, 0, 0) + ms).toISOString();

function syntheticRuns(n: number): RunSummary[] {
  return Array.from({ length: n }, (_, i): RunSummary => ({
    run_id: `run-${String(i).padStart(6, '0')}`,
    status: i % 7 === 0 ? 'failure' : 'success',
    created_at: T(-i * 1000),
    finished_at: T(-i * 1000 + 500),
    duration_ms: 500,
    exit_code: i % 7 === 0 ? 1 : 0,
    model_call_count: 3,
    tool_call_count: 2,
    mutating_tool_count: 0,
    command: ['python', 'agent.py', `--case=${i}`],
    novafabric_version: '0.110.0',
    capsule_path: `/capsules/run-${i}`,
  }));
}

describe('Runs list (virtualized)', () => {
  it('renders a window of rows for 10,000 runs, not 10,000 rows', async () => {
    const runs = syntheticRuns(10_000);
    const { container } = render(
      <RunList
        visibleRuns={runs}
        loadedCount={runs.length}
        totalApprox={runs.length}
        selected={null}
        onSelect={() => {}}
        checkedIds={[]}
        setCheckedIds={() => {}}
        compareA={null}
        setCompareA={() => {}}
        costMap={{}}
        validationStates={{}}
        onValidate={() => {}}
        onAction={() => {}}
        onShowSecrets={() => {}}
        hasMore={false}
        loadingMore={false}
        loadMore={() => {}}
      />,
    );
    await waitFor(() => expect(container.querySelectorAll('[data-index]').length).toBeGreaterThan(0));
    const rendered = container.querySelectorAll('[data-index]').length;
    expect(rendered).toBeLessThanOrEqual(windowBound(VIEWPORT_PX, ROW_PX, 10));
    // The first rows are the ones drawn, and the list still knows its full length.
    const first = container.querySelector<HTMLElement>('[data-index="0"]');
    expect(first).toHaveTextContent('run-000000');
    expect(container.querySelector('[data-index="9999"]')).toBeNull();
    expect(first!.parentElement!.style.height).toBe(`${10_000 * ROW_PX}px`);
  });
});

describe('Run explorer events (paged)', () => {
  function capsuleWithEvents(n: number): FullCapsule {
    const tool_calls = Array.from({ length: n }, (_, i) => ({
      tool_call_id: `T${i}`, started_at: T(i * 10), tool_name: `tool_${i}`,
      status: i % 100 === 99 ? 'error' : 'success',
    }));
    return {
      run_id: 'R-big', capsule_path: '/c/R-big',
      manifest: { run_id: 'R-big', tool_call_count: n },
      trace: [], lineage: [], assets: [], inputs: [], outputs: [],
      model_calls: [], transport_model_calls: [], tool_calls,
    } as unknown as FullCapsule;
  }

  it('renders EVENT_PAGE rows of a 10,000-event capsule and grows one page per "Show more"', () => {
    render(<EventInspector capsule={capsuleWithEvents(10_000)} />);
    expect(screen.getAllByRole('option')).toHaveLength(EVENT_PAGE);
    expect(screen.getByTestId('event-window')).toHaveTextContent(`Showing ${EVENT_PAGE} of ${(10_000).toLocaleString()} events`);
    fireEvent.click(screen.getByRole('button', { name: `Show ${EVENT_PAGE} more` }));
    expect(screen.getAllByRole('option')).toHaveLength(EVENT_PAGE * 2);
  });

  it('the failed-only filter is paged the same way', () => {
    render(<EventInspector capsule={capsuleWithEvents(30_000)} />);
    fireEvent.click(screen.getByRole('checkbox', { name: 'Failed events only' }));
    // 300 failed events (every 100th): still one page rendered.
    expect(screen.getAllByRole('option')).toHaveLength(EVENT_PAGE);
    expect(screen.getByTestId('event-window')).toHaveTextContent(`Showing ${EVENT_PAGE} of 300 events`);
  });
});

describe('Lineage table view (node budget)', () => {
  const edge = (i: number): LineageEdgeRecord => ({
    edge_id: `e${i}`, source: `run:r${String(i).padStart(5, '0')}`, target: 'asset:hub@1', edge_type: 'consumed',
    capsule_run_id: `r${i}`, confidence: 'observed', created_at: T(i), direction: 'source_to_target',
  });
  // 5,000 runs that each consumed one asset: 5,001 nodes, the Lineage tab's largest load.
  const HUGE = Array.from({ length: 5000 }, (_, i) => edge(i));

  const nodeRows = () => within(screen.getByRole('table', { name: /Nodes/ })).getAllByRole('row').length - 1;
  const edgeRows = () => within(screen.getByRole('table', { name: /Edges/ })).getAllByRole('row').length - 1;

  it('lists at most the node budget, and "Show more" stops at the ceiling', () => {
    window.history.replaceState({}, '', '/dashboard?lineage_view=table');
    render(<LineageExplorer edges={HUGE} assets={[]} loadedCount={HUGE.length} truncated={false} filtered={false} />);
    expect(nodeRows()).toBe(ENTITY_NODE_BUDGET);
    expect(edgeRows()).toBeLessThan(ENTITY_NODE_BUDGET);

    let clicks = 0;
    const more = () => screen.queryByRole('button', { name: `Show ${ENTITY_NODE_STEP} more` });
    while (more() && clicks < 100) {
      fireEvent.click(more()!);
      clicks += 1;
    }
    expect(more()).toBeNull();
    expect(clicks).toBe((ENTITY_NODE_CEILING - ENTITY_NODE_BUDGET) / ENTITY_NODE_STEP);
    expect(nodeRows()).toBe(ENTITY_NODE_CEILING);
    // A star graph: one drawn edge per drawn run node.
    expect(edgeRows()).toBe(ENTITY_NODE_CEILING - 1);
    // The cut is stated, not silent.
    expect(screen.getByText(new RegExp(`${5001 - ENTITY_NODE_CEILING} more nodes`))).toBeInTheDocument();
  });
});

describe('Alerts (request limit + virtualized table)', () => {
  function alerts(n: number): AlertRow[] {
    return Array.from({ length: n }, (_, i): AlertRow => ({
      id: `a${i}`, timestamp: T(-i * 1000), event_type: 'ops.quota.breach',
      severity: i % 10 === 0 ? 'critical' : 'warning', subject: `tenant-${i}`,
      outcome: 'emitted', endpoint_id: null, attempts: 1,
    }));
  }

  it('asks the server for 100 alerts', async () => {
    alertsRecent.mockResolvedValue({ alerts: alerts(100), total: 100, alerting_configured: false });
    const { unmount } = render(<AlertsTab />);
    await waitFor(() => expect(alertsRecent).toHaveBeenCalled());
    expect(alertsRecent).toHaveBeenCalledWith(100);
    unmount();
  });

  it('renders a window of rows even when the answer is far larger than asked', async () => {
    alertsRecent.mockResolvedValue({ alerts: alerts(5000), total: 5000, alerting_configured: true });
    const { unmount } = render(<AlertsTab />);
    const body = await screen.findByRole('rowgroup');
    await waitFor(() => expect(within(body).getAllByRole('row').length).toBeGreaterThan(0));
    // DataTable: maxHeight 560 (the scroller reports VIEWPORT_PX), AlertsTab rowHeight 36, overscan 12.
    expect(within(body).getAllByRole('row').length).toBeLessThanOrEqual(windowBound(VIEWPORT_PX, 36, 12));
    expect(screen.getByRole('table')).toHaveAttribute('aria-rowcount', '5001');
    unmount();
  });
});
