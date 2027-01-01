/**
 * A run summary repeats what the capsule's manifest holds, and a manifest can hold
 * any JSON value. The run list, Home and the comparison screens call array methods
 * on `command` and draw the other fields as text.
 */
import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import RunInspector from '@/components/dashboard/tabs/runs/RunInspector';
import { api, setConnection, type FullCapsule, type RunSummary } from '@/lib/api';
import { drawableRun, runLabel } from '@/lib/runUtils';

const odd = (fields: Record<string, unknown>) =>
  ({ run_id: 'run-odd-fields', ...fields }) as unknown as RunSummary;

describe('drawableRun', () => {
  it.each([
    ['a text', 'python train.py', ['python train.py']],
    ['a mapping', { a: 1 }, ['{"a":1}']],
    ['a list holding a mapping', ['python', { a: 1 }], ['python', '{"a":1}']],
    ['nothing', null, []],
  ])('reads a command that is %s as a list of texts', (_name, command, words) => {
    const run = drawableRun(odd({ command }));
    expect(run.command).toEqual(words);
    expect(() => runLabel(run)).not.toThrow();
  });

  it('leaves out a status, duration or exit code that is not one value', () => {
    const run = drawableRun(odd({ status: { code: 1 }, duration_ms: [1], exit_code: { v: 0 } }));
    expect([run.status, run.duration_ms, run.exit_code]).toEqual([null, null, null]);
  });

  it('keeps what is already well formed', () => {
    const fields = { command: ['python', 'a.py'], status: 'success', duration_ms: 12, exit_code: 0 };
    expect(drawableRun(odd(fields))).toMatchObject(fields);
  });
});

describe('the run lists', () => {
  beforeEach(() => {
    setConnection('tok', 'http://127.0.0.1:4321');
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        const runs = [odd({ command: 'python train.py' })];
        return new Response(JSON.stringify({ runs, items: runs }), { status: 200 });
      }),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('answer summaries that can be drawn', async () => {
    expect((await api.listRuns()).runs[0].command).toEqual(['python train.py']);
    expect((await api.searchRuns()).items[0].command).toEqual(['python train.py']);
  });
});

describe('the run detail', () => {
  const show = (manifest: Record<string, unknown>) => {
    const run = drawableRun(odd({}));
    return render(
      <RunInspector
        selected={run} capsule={{ manifest, capsule_path: '/c' } as unknown as FullCapsule}
        detailError={null} runs={[run]} isDistributed detailView="children" setDetailView={() => {}}
        replayResult={null} secretsState={null} forensicsState={null} childrenState={null}
        onSelect={() => {}} onAction={() => {}}
      />,
    );
  };

  it('lists a worker id that is a text, not a list', () => {
    show({ capsule_type: 'parent', worker_run_ids: 'run-2' });
    expect(screen.getByText('1 worker')).toBeInTheDocument();
  });

  it('shows a parent id that is a number', () => {
    show({ capsule_type: 'worker', parent_run_id: 7 });
    expect(screen.getByText('Parent run:')).toBeInTheDocument();
  });
});
