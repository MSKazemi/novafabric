/**
 * Failure-first stepping: from the first observed failure, move to the next and
 * previous one. A missing status is neither a failure to step to nor a success.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { FullCapsule } from '@/lib/api';

const listRuns = vi.fn();
vi.mock('@/lib/api', () => ({
  api: { listRuns: () => listRuns(), getRedactionProof: vi.fn(), getRunFile: vi.fn() },
}));

import EventInspector from '@/components/dashboard/tabs/runs/EventInspector';
import CapsuleInspector from '@/components/capsule/CapsuleInspector';

const T = (ms: number) => new Date(Date.UTC(2026, 10, 27, 10, 0, 0) + ms).toISOString();

function capsule(statuses: Array<string | undefined>): FullCapsule {
  return {
    run_id: 'R1', capsule_path: '/c/R1', manifest: { run_id: 'R1' },
    trace: [], lineage: [], assets: [], inputs: [], outputs: [], model_calls: [], transport_model_calls: [],
    tool_calls: statuses.map((status, i) => ({
      tool_call_id: `T${i}`, started_at: T(i * 100), status, tool_name: `tool_${i}`,
    })),
  } as unknown as FullCapsule;
}

const selected = () => screen.getAllByRole('option').find(o => o.getAttribute('aria-selected') === 'true')!;
const next = () => screen.getByRole('button', { name: 'Next failure' });
const previous = () => screen.getByRole('button', { name: 'Previous failure' });

describe('stepping between failing events', () => {
  it('steps forward and back in recorded order, skipping ok and unrecorded events, without wrapping', () => {
    render(<EventInspector capsule={capsule(['success', 'error', undefined, 'success', 'timeout'])} />);
    expect(selected()).toHaveTextContent('tool_1');
    expect(screen.getByTestId('failure-position')).toHaveTextContent('Failure 1 of 2');
    expect(previous()).toBeDisabled();
    fireEvent.click(next());
    expect(selected()).toHaveTextContent('tool_4');
    expect(screen.getByTestId('failure-position')).toHaveTextContent('Failure 2 of 2');
    expect(next()).toBeDisabled();
    fireEvent.click(previous());
    expect(selected()).toHaveTextContent('tool_1');
  });

  it('steps from a selected event that did not fail', () => {
    render(<EventInspector capsule={capsule(['error', 'success', 'error'])} />);
    fireEvent.click(screen.getAllByRole('option')[1]);
    expect(screen.getByTestId('failure-position')).toHaveTextContent('2 failures');
    fireEvent.click(next());
    expect(selected()).toHaveTextContent('tool_2');
    fireEvent.click(screen.getAllByRole('option')[1]);
    fireEvent.click(previous());
    expect(selected()).toHaveTextContent('tool_0');
  });

  it('offers no stepping when there is at most one failure', () => {
    render(<EventInspector capsule={capsule(['success', 'error', undefined])} />);
    expect(screen.queryByRole('button', { name: 'Next failure' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Previous failure' })).toBeNull();
  });
});

describe('compare picker run outcome', () => {
  it('shows success only for a recorded success', async () => {
    const run = (run_id: string, status: string | undefined, exit_code: number | null) =>
      ({ run_id, status, exit_code, created_at: T(0), command: [run_id] });
    listRuns.mockResolvedValue({ runs: [
      run('ok-run', 'success', 0), run('no-status', undefined, null), run('live-run', 'running', null),
      run('bad-run', 'failure', null), run('exit-run', undefined, 2),
    ] });
    render(
      <CapsuleInspector
        capsuleData={{ capsule: { run_id: 'R1' }, capsuleYaml: '', modelCalls: [], toolCalls: [], trace: [] }}
        onCompareTo={() => {}}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Compare against…' }));
    const dots = await screen.findAllByRole('img', { name: /^Run outcome: / });
    const byRun = Object.fromEntries(dots.map(d => [
      d.closest('button')!.textContent!.match(/(ok-run|no-status|live-run|bad-run|exit-run)/)![1],
      d.getAttribute('aria-label'),
    ]));
    expect(byRun).toEqual({
      'ok-run': 'Run outcome: success',
      'no-status': 'Run outcome: unknown',
      'live-run': 'Run outcome: unknown',
      'bad-run': 'Run outcome: failed',
      'exit-run': 'Run outcome: failed',
    });
  });
});
