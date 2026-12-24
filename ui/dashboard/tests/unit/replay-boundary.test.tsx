/**
 * Each replay mode states what it runs live, what it serves from the record and what it
 * blocks — on the card before a command is copied, in the confirm dialog before a replay
 * is started, and on the result.
 */
import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import ReplayWorkspace from '@/components/replay/ReplayWorkspace';
import { REPLAY_BOUNDARIES, appliedBoundary } from '@/components/replay/boundary';
import { REPLAY_MODES } from '@/components/replay/modes';
import { buildActionMeta } from '@/components/dashboard/tabs/runs/actionMeta';
import RunInspector from '@/components/dashboard/tabs/runs/RunInspector';
import type { RunAction, ReplayResult } from '@/components/dashboard/tabs/runs/types';
import type { FullCapsule, ReplayabilityView, RunSummary } from '@/lib/api';

const run = { run_id: 'R1', status: 'success', command: ['python', 'a.py'], capsule_path: '/runs/R1' } as unknown as RunSummary;

const capsule = {
  run_id: 'R1', capsule_path: '/runs/R1', manifest: { run_id: 'R1' }, trace: [],
  model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
} as unknown as FullCapsule;

const result = (mode: string, status: string): ReplayResult => ({
  replay_id: 'P1', replay_of_run_id: 'R1', mode, status, start_time: 's', end_time: 'e', duration_ms: 1,
  policy_flags_used: [], env_warnings: [], model_calls_mocked: 0, tool_calls_mocked: 0,
});

describe('replay boundaries', () => {
  it('every mode card shows its three statements', async () => {
    const view = { run_id: 'R1', current: null, recorded: null } as unknown as ReplayabilityView;
    render(<ReplayWorkspace run={run} capsulePath="/runs/R1" onAction={() => {}} load={async () => view} />);
    for (const mode of REPLAY_MODES) {
      const card = await screen.findByRole('article', { name: mode.title });
      for (const term of ['Runs live', 'Served from the record', 'Blocked']) {
        expect(within(card).getByText(term)).toBeInTheDocument();
      }
      for (const text of Object.values(REPLAY_BOUNDARIES[mode.id])) expect(card).toHaveTextContent(text);
    }
  });

  it('claims nothing live for a mode that executes nothing, and something live for a re-run', () => {
    for (const mode of REPLAY_MODES) {
      expect(REPLAY_BOUNDARIES[mode.id].live.startsWith('Nothing')).toBe(!mode.executesWorkload);
    }
  });

  it.each([
    ['replay', 'forensic'], ['dry-run', 'dry-run'], ['semantic', 'semantic'], ['exact', 'exact'],
  ] as const)('the %s confirm dialog states the boundary before anything starts', (action, key) => {
    const description = buildActionMeta({ run, action: action as RunAction })?.description ?? '';
    for (const text of Object.values(REPLAY_BOUNDARIES[key])) expect(description).toContain(text);
  });

  it('says that an intervention refuses a model request with no recorded answer', () => {
    const { live, blocked } = REPLAY_BOUNDARIES.intervention;
    expect(blocked).toMatch(/^A model request with no recorded answer that replay intercepts .* is refused, not sent, and fails the intervention\./);
    expect(live).not.toMatch(/no recorded answer/);
  });

  it('does not promise ALLOW / BLOCK for the forensic dry run, which marks every call MOCK', () => {
    const description = buildActionMeta({ run, action: 'dry-run' })?.description ?? '';
    expect(description).not.toMatch(/ALLOW|would be blocked/);
    expect(description).toContain('MOCK');
  });

  it('applies the dry-run boundary to any dry run, and none to a re-run', () => {
    expect(appliedBoundary('mocked', 'dry_run')).toBe(REPLAY_BOUNDARIES['dry-run']);
    expect(appliedBoundary('forensic', 'success')).toBe(REPLAY_BOUNDARIES.forensic);
    expect(appliedBoundary('mocked', 'success')).toBeNull();
    expect(appliedBoundary('intervention', 'failure')).toBeNull();
    expect(appliedBoundary(null, null)).toBeNull();
  });

  it.each(['forensic', 'semantic', 'exact'] as const)('the %s result shows what applied', mode => {
    render(
      <RunInspector
        selected={run} capsule={capsule} detailError={null} runs={[run]} isDistributed={false}
        detailView="replay" setDetailView={() => {}} replayResult={{ runId: 'R1', result: result(mode, 'success') }}
        secretsState={null} childrenState={null} forensicsState={null}
        onSelect={() => {}} onAction={() => {}}
      />,
    );
    expect(screen.getByText(REPLAY_BOUNDARIES[mode].recorded)).toBeInTheDocument();
  });
});
