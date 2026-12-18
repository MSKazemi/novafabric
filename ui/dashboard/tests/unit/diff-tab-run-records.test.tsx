/**
 * Issue #270 — what the Diff tab asks the server for.
 *
 * A run's records can be tens of megabytes, and the server builds them while it
 * may still hold the comparison. So the tab asks for them only after the
 * comparison was answered, one run at a time, once per run, and not at all for a
 * comparison the server refused.
 */
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import DiffTab from '@/components/dashboard/tabs/DiffTab';
import { ServeApiError } from '@/lib/api';

const { diffMock, getRunMock } = vi.hoisted(() => ({ diffMock: vi.fn(), getRunMock: vi.fn() }));
vi.mock('@/lib/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { diff: diffMock, listRuns: vi.fn().mockResolvedValue({ runs: [] }), getRun: getRunMock },
}));
// Shows which run's records reached which side.
vi.mock('@/components/diff/TraceDiffGraph', () => ({
  default: ({ traceA, traceB }: { traceA: { of: string }[]; traceB: { of: string }[] }) => (
    <p data-testid="sides">{`${traceA[0]?.of}|${traceB[0]?.of}`}</p>
  ),
}));

const response = (a: string, b: string) => ({
  run_a_id: a,
  run_b_id: b,
  report: {
    run_a_id: a, run_b_id: b, env_changes: [], tool_call_pairs: [], output_changes: [],
    model_call_pairs: [{ changed: false, model_call_id_a: 'MC-1', model_call_id_b: 'MC-1' }],
    first_divergence: null,
  },
  summary: { changed: 0, added: 0, removed: 0 },
  has_changes: false,
  skipped_malformed_lines: { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } },
});

const capsule = (id: string) => ({ run_id: id, trace: [{ of: id }], model_calls: [], tool_calls: [] });
const asked = () => getRunMock.mock.calls.map(c => c[0]);

function compare(a: string, b: string) {
  fireEvent.change(screen.getByLabelText('Run A'), { target: { value: a } });
  fireEvent.change(screen.getByLabelText('Run B'), { target: { value: b } });
  fireEvent.click(screen.getByRole('button', { name: 'Diff' }));
}

async function sides() {
  fireEvent.click(await screen.findByRole('button', { name: /Trace comparison/ }));
  return screen.getByTestId('sides').textContent;
}

beforeEach(() => {
  diffMock.mockReset().mockImplementation(async (a: string, b: string) => response(a, b));
  getRunMock.mockReset().mockImplementation(async (id: string) => capsule(id));
  sessionStorage.clear();
  window.history.replaceState({}, '', '/');
});
afterEach(cleanup);

describe('the run records the Diff tab asks for', () => {
  it('asks once per run, after the comparison, one run at a time', async () => {
    let answer!: (value: unknown) => void;
    let first!: (value: unknown) => void;
    diffMock.mockImplementation(() => new Promise(resolve => { answer = resolve; }));
    getRunMock.mockImplementationOnce(() => new Promise(resolve => { first = resolve; }));
    render(<DiffTab />);
    compare('RUN-A', 'RUN-B');
    await waitFor(() => expect(diffMock).toHaveBeenCalledTimes(1));
    expect(asked()).toEqual([]);

    answer(response('RUN-A', 'RUN-B'));
    await waitFor(() => expect(asked()).toEqual(['RUN-A']));
    first(capsule('RUN-A'));
    expect(await sides()).toBe('RUN-A|RUN-B');
    expect(asked()).toEqual(['RUN-A', 'RUN-B']);
  });

  it('asks once when both sides name the same run', async () => {
    render(<DiffTab />);
    compare('RUN-A', 'RUN-A');
    expect(await sides()).toBe('RUN-A|RUN-A');
    expect(asked()).toEqual(['RUN-A']);
  });

  it('keeps the records it has when A and B are swapped, on the other sides', async () => {
    render(<DiffTab />);
    compare('RUN-A', 'RUN-B');
    expect(await sides()).toBe('RUN-A|RUN-B');

    fireEvent.click(screen.getByRole('button', { name: 'Swap run A and run B' }));
    await waitFor(() => expect(diffMock).toHaveBeenLastCalledWith('RUN-B', 'RUN-A'));
    expect(await sides()).toBe('RUN-B|RUN-A');
    expect(asked()).toEqual(['RUN-A', 'RUN-B']);
  });

  it('reads the records again when the comparison is asked for again', async () => {
    render(<DiffTab />);
    compare('RUN-A', 'RUN-B');
    await sides();
    fireEvent.click(screen.getByRole('button', { name: 'Diff' }));
    await waitFor(() => expect(asked()).toHaveLength(4));
  });

  it('shows why a comparison was refused as too large, and asks for no records', async () => {
    const message = 'Not compared: these two runs hold 200,000 model-call and tool-call records, above the API limit of 100,000. `nova diff RUN-A RUN-B` compares them without a limit.';
    diffMock.mockRejectedValue(new ServeApiError(413, message));
    render(<DiffTab />);
    compare('RUN-A', 'RUN-B');
    expect(await screen.findByText(message, { exact: false })).toBeInTheDocument();
    expect(asked()).toEqual([]);
    expect(screen.queryByTestId('aligned-diff')).toBeNull();
    expect(screen.queryByText(/No differences/)).toBeNull();
  });

  it('says why the records of a run are not shown when the server refuses them', async () => {
    const message = 'Not shown: the record files of this run hold 70,000,000 bytes, above the API limit.';
    getRunMock.mockImplementation(async (id: string) => {
      if (id === 'RUN-B') throw new ServeApiError(413, message);
      return capsule(id);
    });
    render(<DiffTab />);
    compare('RUN-A', 'RUN-B');
    const notice = await screen.findByText(message, { exact: false });
    expect(notice).toHaveTextContent('RUN-B');
    expect(screen.queryByRole('button', { name: /Trace comparison/ })).toBeNull();

    // The next comparison, with both runs answered, says nothing of it.
    getRunMock.mockImplementation(async (id: string) => capsule(id));
    fireEvent.click(screen.getByRole('button', { name: 'Diff' }));
    expect(await sides()).toBe('RUN-A|RUN-B');
    expect(screen.queryByText(message, { exact: false })).toBeNull();
  });

  it('says that a run changed while its records were read', async () => {
    const message = 'Not shown: run changed while reading, retry.';
    getRunMock.mockImplementation(async (id: string) => {
      if (id === 'RUN-A') throw new ServeApiError(409, message);
      return capsule(id);
    });
    render(<DiffTab />);
    compare('RUN-A', 'RUN-B');
    expect(await screen.findByText(message, { exact: false })).toHaveTextContent('RUN-A');
  });

  it('asks for no records for the N-run cards, which show none', async () => {
    render(<DiffTab initialIds={['RUN-A', 'RUN-B', 'RUN-C']} />);
    await waitFor(() => expect(screen.getAllByText('no differences')).toHaveLength(2));
    expect(asked()).toEqual([]);
  });
});
