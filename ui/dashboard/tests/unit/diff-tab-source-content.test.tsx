/**
 * Issue #270 — the Diff tab shows no run content that is not the content of the
 * runs it names, and keeps none of it outside the page.
 *
 * - The session entry that brings a comparison back holds the two run ids only:
 *   no record, no report. Coming back asks the server again, so a run that is now
 *   refused or gone is said so instead of being replayed from a copy.
 * - Picking another run drops the old pair's trace comparison, never relabels it.
 * - An N-run comparison keeps naming the baseline it was computed against.
 */
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import DiffTab from '@/components/dashboard/tabs/DiffTab';

const { diffMock, listRunsMock, getRunMock } = vi.hoisted(() => ({
  diffMock: vi.fn(), listRunsMock: vi.fn(), getRunMock: vi.fn(),
}));
vi.mock('@/lib/api', () => ({
  api: { diff: diffMock, listRuns: listRunsMock, getRun: getRunMock },
}));

const KEY = 'nova_diff_last';
const CONTENT = 'PROMPT-CONTENT-7f3a';

function httpError(status: number, message: string): Error {
  return Object.assign(new Error(message), { status });
}

const ZERO = { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } };

function diffBody(a: string, b: string) {
  return {
    run_a_id: a,
    run_b_id: b,
    report: {
      run_a_id: a, run_b_id: b, env_changes: [], tool_call_pairs: [], output_changes: [],
      model_call_pairs: [{ changed: true, response_changed: true, model_call_id_a: 'MC-1', model_call_id_b: 'MC-1' }],
    },
    summary: { changed: 1, added: 0, removed: 0 },
    has_changes: true,
    skipped_malformed_lines: ZERO,
  };
}

const capsule = (id: string) => ({
  run_id: id,
  trace: [],
  model_calls: [{ model_call_id: 'MC-1', 'gen_ai.request.messages': [{ role: 'user', content: CONTENT }] }],
  tool_calls: [],
});

const RUN = (id: string, created_at: string) => ({
  run_id: id, command: ['python', `jobs/${id}/main.py`], created_at, exit_code: 0,
});

/** Every value the tab left in web storage, as one string. */
function storedText(): string {
  return [sessionStorage, localStorage]
    .flatMap(s => Array.from({ length: s.length }, (_, i) => s.getItem(s.key(i)!) ?? ''))
    .join('\n');
}

beforeEach(() => {
  listRunsMock.mockResolvedValue({ runs: [RUN('R1', '2026-12-01'), RUN('R2', '2026-12-02'), RUN('R3', '2026-12-03')] });
  diffMock.mockImplementation(async (a: string, b: string) => diffBody(a, b));
  getRunMock.mockImplementation(async (id: string) => capsule(id));
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState({}, '', '/');
});

describe('DiffTab session entry', () => {
  it('holds the two run ids and no record content', async () => {
    render(<DiffTab initialIds={['R1', 'R2']} />);
    await screen.findByTestId('aligned-diff');
    await waitFor(() => expect(sessionStorage.getItem(KEY)).not.toBeNull());
    expect(JSON.parse(sessionStorage.getItem(KEY)!)).toEqual({ fromId: 'R1', toId: 'R2' });
    expect(storedText()).not.toContain(CONTENT);
  });

  it('brings the comparison back by asking the server again', async () => {
    sessionStorage.setItem(KEY, JSON.stringify({ fromId: 'R1', toId: 'R2' }));
    render(<DiffTab />);
    await screen.findByTestId('aligned-diff');
    expect(diffMock).toHaveBeenCalledTimes(1);
    expect(diffMock).toHaveBeenCalledWith('R1', 'R2');
  });

  it.each([
    [403, 'run belongs to another tenant', /Access refused \(run belongs to another tenant\)/],
    [404, 'run not found: R2', /Not found: a run in this comparison is not in the store/],
  ])('shows the %s answer, never a kept copy, when the run can no longer be read', async (status, detail, shown) => {
    // An entry holding more than the ids: a report and both capsules.
    sessionStorage.setItem(KEY, JSON.stringify({
      fromId: 'R1', toId: 'R2', raw: diffBody('R1', 'R2'),
      result: { run_a_id: 'R1', run_b_id: 'R2', summary: { changed: 1, added: 0, removed: 0 } },
      capsuleA: capsule('R1'), capsuleB: capsule('R2'),
    }));
    diffMock.mockRejectedValue(httpError(status, detail));
    getRunMock.mockRejectedValue(httpError(status, detail));

    render(<DiffTab />);
    expect(await screen.findByText(shown)).toBeInTheDocument();
    expect(screen.queryByTestId('aligned-diff')).toBeNull();
    expect(screen.queryByText('Trace comparison')).toBeNull();
    expect(screen.queryByText('Structural diff')).toBeNull();
    expect(document.body.textContent).not.toContain(CONTENT);
    expect(storedText()).not.toContain(CONTENT);
    expect(sessionStorage.getItem(KEY)).toBeNull();
  });

  it.each(['not json', 'null', '{"fromId":7,"toId":"R2"}', '{"fromId":"R1"}', '{"fromId":"../etc","toId":"R2"}'])(
    'drops an unusable entry (%s) without asking the server',
    async (entry) => {
      sessionStorage.setItem(KEY, entry);
      render(<DiffTab />);
      await screen.findByText('Recent runs');
      expect(diffMock).not.toHaveBeenCalled();
      expect(sessionStorage.getItem(KEY)).toBeNull();
    },
  );

  it('reduces a larger entry even when the URL names another pair', async () => {
    sessionStorage.setItem(KEY, JSON.stringify({ fromId: 'R1', toId: 'R2', capsuleA: capsule('R1') }));
    window.history.replaceState({}, '', '/?run_a=R3');
    render(<DiffTab />);
    await screen.findByText('Recent runs');
    expect(storedText()).not.toContain(CONTENT);
    expect(screen.getByLabelText('Run A')).toHaveValue('R3');
  });
});

describe('DiffTab picking another run', () => {
  async function compare() {
    render(<DiffTab initialIds={['R1', 'R2']} />);
    await screen.findByText('Trace comparison');
  }

  it('drops the old trace comparison when a run id is typed', async () => {
    await compare();
    fireEvent.change(screen.getByLabelText('Run A'), { target: { value: 'R3' } });
    expect(screen.queryByText('Trace comparison')).toBeNull();
    expect(screen.queryByTestId('aligned-diff')).toBeNull();
  });

  it('drops the old trace comparison when a recent run is picked', async () => {
    await compare();
    fireEvent.click(screen.getAllByRole('button', { name: /^B: use / })[0]);
    expect(screen.queryByText('Trace comparison')).toBeNull();
  });
});

describe('DiffTab N-run baseline', () => {
  it('keeps naming the baseline the comparisons were computed against', async () => {
    render(<DiffTab initialIds={['R1', 'R2', 'R3']} />);
    await waitFor(() => expect(document.querySelectorAll('[data-verdict]').length).toBeGreaterThanOrEqual(2));
    const baseline = () => screen.getByText(/^Baseline:/).textContent;
    expect(baseline()).toContain('R1');

    fireEvent.change(screen.getByLabelText('Run A'), { target: { value: 'ZZ' } });
    expect(baseline()).toContain('R1');
    expect(baseline()).not.toContain('ZZ');
  });
});
