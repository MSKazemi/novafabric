/**
 * `skipped_lines` from /run-lineage and /children reaches every view that shows
 * their results, so a partial answer never reads as a complete one.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LineageNeighbours } from '@/components/dashboard/tabs/runs/ExplorerPanels';
import { RunSpoolLineagePanel } from '@/components/dashboard/tabs/runs/ParityPanels';
import RunInspector, { type ChildrenState } from '@/components/dashboard/tabs/runs/RunInspector';
import { api, type FullCapsule, type RunSummary } from '@/lib/api';

const edge = { source_run_id: 'R1', target_run_id: 'R2', edge_type: 'spawned' };
const answer = (edges: Array<Record<string, unknown>>, skipped_lines?: number) => ({
  ok: true, run_id: 'R1', edge_types_filter: null, edges, count: edges.length, skipped_lines,
});
const note = (n: number) =>
  `${n} lineage line${n === 1 ? ' was' : 's were'} not shown (over 1 MB, or not a readable record).`;

afterEach(() => vi.restoreAllMocks());

describe('Lineage neighbours', () => {
  it('says how many lines were left out', async () => {
    vi.spyOn(api, 'runSpoolLineage').mockResolvedValue(answer([edge], 2));
    render(<LineageNeighbours runId="R1" onOpen={() => {}} />);
    expect(await screen.findByText(note(2))).toBeInTheDocument();
  });

  it.each([0, undefined])('says nothing when skipped_lines is %s', async (skipped) => {
    vi.spyOn(api, 'runSpoolLineage').mockResolvedValue(answer([edge], skipped));
    render(<LineageNeighbours runId="R1" onOpen={() => {}} />);
    expect(await screen.findByText('R2')).toBeInTheDocument();
    expect(screen.queryByText(/not shown/)).not.toBeInTheDocument();
  });

  it('does not claim "none recorded" when lines were left out', async () => {
    vi.spyOn(api, 'runSpoolLineage').mockResolvedValue(answer([], 1));
    render(<LineageNeighbours runId="R1" onOpen={() => {}} />);
    expect(await screen.findByText(note(1))).toBeInTheDocument();
    expect(screen.getByText('No lineage edges to show for this run.')).toBeInTheDocument();
    expect(screen.queryByText(/No lineage edges recorded/)).not.toBeInTheDocument();
  });
});

describe('Run Lineage Edges panel', () => {
  async function query() {
    const user = userEvent.setup();
    render(<RunSpoolLineagePanel runIds={['R1']} />);
    await user.type(screen.getByLabelText('Run ID'), 'R1');
    await user.click(screen.getByRole('button', { name: 'Query' }));
  }

  it('says how many lines were left out', async () => {
    vi.spyOn(api, 'runSpoolLineage').mockResolvedValue(answer([edge], 4));
    await query();
    expect(await screen.findByText(note(4))).toBeInTheDocument();
  });

  it('does not claim "none recorded" when lines were left out', async () => {
    vi.spyOn(api, 'runSpoolLineage').mockResolvedValue(answer([], 3));
    await query();
    expect(await screen.findByText(note(3))).toBeInTheDocument();
    expect(screen.getByText('No lineage edges to show for this run.')).toBeInTheDocument();
  });
});

describe('Children view', () => {
  const run: RunSummary = {
    run_id: 'R1', status: 'success', created_at: '2026-09-20T10:00:00Z', finished_at: null,
    duration_ms: 1, exit_code: 0, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
    command: ['python'], novafabric_version: '0.102.1', capsule_path: '/c/R1',
  };
  const capsule = {
    run_id: 'R1', capsule_path: '/c/R1', manifest: { run_id: 'R1' }, trace: [],
    model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
  } as unknown as FullCapsule;

  function show(data: ChildrenState['data']) {
    render(
      <RunInspector
        selected={run} capsule={capsule} detailError={null} runs={[run]} isDistributed
        detailView="children" setDetailView={() => {}} replayResult={null} secretsState={null}
        childrenState={{ runId: 'R1', loading: false, error: null, data }} forensicsState={null}
        onSelect={() => {}} onAction={() => {}}
      />,
    );
  }

  it('says how many lines were left out beside the children', () => {
    const child = { run_id: 'R2', status: null, edge_type: 'spawned', exit_code: null };
    show({ child_count: 1, children: [child], skipped_lines: 5 });
    expect(screen.getByText(note(5))).toBeInTheDocument();
    expect(screen.getByText('R2')).toBeInTheDocument();
  });

  it('says it when no child is left to show', () => {
    show({ child_count: 0, children: [], skipped_lines: 1 });
    expect(screen.getByText(note(1))).toBeInTheDocument();
    expect(screen.getByText(/No child runs to show\./)).toBeInTheDocument();
  });

  it('is unchanged when nothing was left out', () => {
    show({ child_count: 0, children: [], skipped_lines: 0 });
    expect(screen.getByText(/No child runs\./)).toBeInTheDocument();
    expect(screen.queryByText(/not shown/)).not.toBeInTheDocument();
  });
});
