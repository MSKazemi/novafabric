/**
 * The views of the run tree and lineage routes show when a capsule's seal does not
 * verify: `seal_invalid` per run or edge, `seal_status` for the run asked about.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LineageImportPanel, OpenLineageExportPanel } from '@/components/dashboard/tabs/LineageTab';
import { LineageNeighbours } from '@/components/dashboard/tabs/runs/ExplorerPanels';
import { CapsuleTreePanel, RunSpoolLineagePanel } from '@/components/dashboard/tabs/runs/ParityPanels';
import RunInspector from '@/components/dashboard/tabs/runs/RunInspector';
import { api, type CapsuleTreeNode, type FullCapsule, type RunSummary } from '@/lib/api';

const BROKEN = 'The seal of this run failed verification.';
const broken = { seal_status: 'invalid', seal_reason: 'seal_failed' };
const edge = { source_run_id: 'R2', target_run_id: 'R1', edge_type: 'spawned' };
const node = (run_id: string, extra: Partial<CapsuleTreeNode> = {}): CapsuleTreeNode => ({
  run_id, status: 'success', capsule_role: 'CHILD', is_synthetic: false, children: [], ...extra,
});

afterEach(() => vi.restoreAllMocks());

async function ask(button: string, label = 'Run ID') {
  const user = userEvent.setup();
  await user.type(screen.getByLabelText(label), 'R1');
  await user.click(screen.getByRole('button', { name: button }));
}

describe('run tree', () => {
  it('badges only the node whose seal is invalid', async () => {
    vi.spyOn(api, 'runTree').mockResolvedValue({
      ok: true, total_nodes: 3, orphans: [],
      root: node('R1', { children: [node('R2', { seal_invalid: true }), node('R3')] }),
    });
    render(<CapsuleTreePanel runIds={['R1']} />);
    await ask('Load tree');
    expect(await screen.findByText('seal invalid')).toBeInTheDocument();
  });
});

describe('run lineage', () => {
  const answer = { ok: true, run_id: 'R1', edge_types_filter: null, count: 1 };

  it('marks the edge and says so about the run asked about', async () => {
    vi.spyOn(api, 'runSpoolLineage').mockResolvedValue({
      ...answer, ...broken, edges: [{ ...edge, seal_invalid: true }],
    });
    render(<RunSpoolLineagePanel runIds={['R1']} />);
    await ask('Query');
    expect(await screen.findByText(BROKEN)).toBeInTheDocument();
    expect(screen.getByText('edge: seal invalid')).toBeInTheDocument();
  });

  it('marks the neighbour edge', async () => {
    vi.spyOn(api, 'runSpoolLineage').mockResolvedValue({
      ...answer, ...broken, edges: [{ ...edge, seal_invalid: true }],
    });
    render(<LineageNeighbours runId="R1" onOpen={() => {}} />);
    expect(await screen.findByText('edge: seal invalid')).toBeInTheDocument();
    expect(screen.getByText(BROKEN)).toBeInTheDocument();
  });

  it('says nothing for sound capsules', async () => {
    vi.spyOn(api, 'runSpoolLineage').mockResolvedValue({ ...answer, edges: [edge] });
    render(<LineageNeighbours runId="R1" onOpen={() => {}} />);
    expect(await screen.findByText('R2')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.queryByText(/seal invalid/)).not.toBeInTheDocument();
  });
});

describe('child runs', () => {
  it('badges the broken child and says when the parent is broken', () => {
    const child = { run_id: 'R2', status: 'success', edge_type: 'spawned', exit_code: 0 };
    const run = { run_id: 'R1' } as RunSummary;
    render(
      <RunInspector
        selected={run} capsule={{ manifest: {}, capsule_path: '/c/R1' } as unknown as FullCapsule}
        detailError={null} runs={[run]} isDistributed detailView="children" setDetailView={() => {}}
        replayResult={null} secretsState={null} forensicsState={null}
        childrenState={{
          runId: 'R1', loading: false, error: null,
          data: { ...broken, child_count: 1, children: [{ ...child, seal_invalid: true }] },
        }}
        onSelect={() => {}} onAction={() => {}}
      />,
    );
    expect(screen.getByText(BROKEN)).toBeInTheDocument();
    expect(screen.getByText('seal invalid')).toBeInTheDocument();
  });
});

describe('validate distributed run', () => {
  it('says when the parent capsule it judged has a broken seal', async () => {
    vi.spyOn(api, 'validateDistributed').mockResolvedValue({
      ok: true, status: 'COMPLETE', message: 'COMPLETE: 1/1 children arrived', exit_code: 0,
      run_id: 'R1', ...broken,
    });
    const run = { run_id: 'R1' } as RunSummary;
    const manifest = { run_id: 'R1', capsule_type: 'parent', worker_run_ids: ['R2'] };
    render(
      <RunInspector
        selected={run} capsule={{ manifest, capsule_path: '/c/R1' } as unknown as FullCapsule}
        detailError={null} runs={[run]} isDistributed detailView="inspect" setDetailView={() => {}}
        replayResult={null} secretsState={null} forensicsState={null} childrenState={null}
        onSelect={() => {}} onAction={() => {}}
      />,
    );
    await userEvent.setup().click(screen.getByRole('button', { name: 'Validate distributed run' }));
    expect(await screen.findByText(BROKEN)).toBeInTheDocument();
  });
});

describe('lineage tab', () => {
  it('says when the OpenLineage events were read from a broken capsule', async () => {
    vi.spyOn(api, 'lineageEmitOpenLineage').mockResolvedValue({
      ok: true, run_id: 'R1', event_count: 0, events: [], ...broken,
    });
    render(<OpenLineageExportPanel runIds={['R1']} />);
    await ask('Export events');
    expect(await screen.findByText(BROKEN)).toBeInTheDocument();
  });

  it('says how many lineage lines are not in the OpenLineage events', async () => {
    vi.spyOn(api, 'lineageEmitOpenLineage').mockResolvedValue({
      ok: true, run_id: 'R1', event_count: 2, events: [{}, {}], skipped_lines: 3,
    });
    render(<OpenLineageExportPanel runIds={['R1']} />);
    await ask('Export events');
    expect(await screen.findByText(/3 lines of lineage\.jsonl could not be read/)).toBeInTheDocument();
  });

  it('names the imported runs whose seal is invalid', async () => {
    vi.spyOn(api, 'lineageImport').mockResolvedValue({
      ok: true, capsule_path: 'R1', imported: 2, skipped: 0, file_count: 2, note: 'done',
      seal_invalid_runs: ['R7', 'R8'],
    });
    render(<LineageImportPanel runIds={['R1']} />);
    await ask('Import', 'Capsule path or run ID');
    expect(await screen.findByRole('alert')).toHaveTextContent('R7, R8');
  });

  it('names the imported runs whose lineage could not be read', async () => {
    vi.spyOn(api, 'lineageImport').mockResolvedValue({
      ok: false, capsule_path: 'R1', imported: 1, skipped: 0, file_count: 2, note: 'done',
      invalid_runs: ['R9'],
    });
    render(<LineageImportPanel runIds={['R1']} />);
    await ask('Import', 'Capsule path or run ID');
    expect(await screen.findByRole('alert')).toHaveTextContent('could not be imported from: R9');
  });
});
