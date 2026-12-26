/**
 * Issue #270 — denied-run states in the Diff tab.
 *
 * - A failed run-list load (403, 401, network) is said in an alert with Retry,
 *   never left as an empty picker.
 * - A 401/403 on `/api/diff` reads "Access refused (<server reason>)", with no
 *   aligned view, no diff table and no verdict, so it is never "no differences".
 * - A 404 on `/api/diff` says a run was not found, and is not called a refusal.
 * - An N-run card whose comparison is refused says so and carries no verdict badge.
 */
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import DiffTab, { diffFailureMessage } from '@/components/dashboard/tabs/DiffTab';

const { diffMock, listRunsMock } = vi.hoisted(() => ({ diffMock: vi.fn(), listRunsMock: vi.fn() }));
vi.mock('@/lib/api', () => ({
  api: {
    diff: diffMock,
    listRuns: listRunsMock,
    getRun: vi.fn().mockRejectedValue(new Error('not mocked')),
  },
}));

/** What `ServeApiError` is to the UI: an Error carrying the HTTP status. */
function httpError(status: number, message: string): Error {
  return Object.assign(new Error(message), { status });
}

const RUN = (id: string, created_at: string) => ({
  run_id: id, command: ['python', `jobs/${id}/main.py`], created_at, exit_code: 0,
});

/** A complete comparison that found nothing: the case that must never be faked. */
const NO_DIFFERENCES = {
  run_a_id: 'BASE', run_b_id: 'SAME',
  report: { env_changes: [], model_call_pairs: [], tool_call_pairs: [], output_changes: [] },
  summary: { changed: 0, added: 0, removed: 0 },
  has_changes: false,
  skipped_malformed_lines: { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } },
};

afterEach(() => {
  cleanup();
  diffMock.mockReset();
  listRunsMock.mockReset();
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState({}, '', '/');
});

/** Nothing of a comparison is on screen: no aligned view, no verdict, no "identical". */
function expectNoComparison() {
  expect(screen.queryByTestId('aligned-diff')).toBeNull();
  expect(document.querySelector('[data-verdict]')).toBeNull();
  expect(screen.queryByText(/no differences/i)).toBeNull();
  expect(screen.queryByText(/identical/i)).toBeNull();
}

describe('diffFailureMessage', () => {
  it('words a 403 and a 401 as a refusal with the server reason', () => {
    expect(diffFailureMessage(httpError(403, 'run belongs to another tenant'), 'both runs'))
      .toMatch(/^Access refused \(run belongs to another tenant\)\..*both runs\.$/);
    expect(diffFailureMessage(httpError(401, 'session expired'), 'the runs list'))
      .toMatch(/^Access refused \(session expired\)\./);
  });

  it('words a 404 as not found, never as a refusal', () => {
    const msg = diffFailureMessage(httpError(404, 'run not found: RUN-X'), 'both runs');
    expect(msg).toMatch(/^Not found: a run in this comparison is not in the store/);
    expect(msg).toContain('run not found: RUN-X');
    expect(msg).not.toMatch(/Access refused/);
  });

  it('passes any other failure through unchanged', () => {
    expect(diffFailureMessage(new TypeError('Failed to fetch'), 'both runs')).toBe('Failed to fetch');
    expect(diffFailureMessage(httpError(422, 'cannot compare: bad capsule'), 'both runs'))
      .toBe('cannot compare: bad capsule');
  });
});

describe('DiffTab run list failures', () => {
  it('shows a refused run list as refused, not as an empty picker', async () => {
    listRunsMock.mockRejectedValue(httpError(403, "scope 'read' required"));
    render(<DiffTab />);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent("Refused: the run listRefused by the server (HTTP 403): scope 'read' required");
    expect(screen.queryByText('Suggested pairs')).toBeNull();
    expect(screen.queryByText('Recent runs')).toBeNull();
  });

  it('shows a network failure and loads the list again on Retry', async () => {
    listRunsMock.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    listRunsMock.mockResolvedValueOnce({ runs: [RUN('R1', '2026-12-01'), RUN('R2', '2026-12-02')] });
    render(<DiffTab />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load the run listFailed to fetch');

    fireEvent.click(screen.getByRole('button', { name: 'Retry loading the run list' }));
    await screen.findByText('Recent runs');
    expect(listRunsMock).toHaveBeenCalledTimes(2);
    expect(screen.queryByText(/Could not load the run list/)).toBeNull();
  });
});

describe('DiffTab refused or missing comparison', () => {
  it('shows a 403 on /api/diff as "Access refused" with no diff and no verdict', async () => {
    listRunsMock.mockResolvedValue({ runs: [] });
    diffMock.mockRejectedValue(httpError(403, 'run belongs to another tenant'));
    render(<DiffTab initialIds={['RUN-A', 'RUN-B']} />);
    await waitFor(() => expect(diffMock).toHaveBeenCalledWith('RUN-A', 'RUN-B'));
    expect(await screen.findByRole('alert')).toHaveTextContent('Access refused (run belongs to another tenant)');
    expectNoComparison();
  });

  it('shows a 401 on /api/diff as "Access refused" too', async () => {
    listRunsMock.mockResolvedValue({ runs: [] });
    diffMock.mockRejectedValue(httpError(401, 'session expired — reconnect with the current token from the terminal'));
    render(<DiffTab initialIds={['RUN-A', 'RUN-B']} />);
    expect(await screen.findByRole('alert')).toHaveTextContent(/Access refused \(session expired/);
    expectNoComparison();
  });

  it('shows a 404 for one run as not found, not as refused', async () => {
    listRunsMock.mockResolvedValue({ runs: [] });
    diffMock.mockRejectedValue(httpError(404, 'run not found: RUN-B'));
    render(<DiffTab initialIds={['RUN-A', 'RUN-B']} />);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Not found: a run in this comparison is not in the store');
    expect(alert).toHaveTextContent('run not found: RUN-B');
    expect(alert).not.toHaveTextContent('Access refused');
    expectNoComparison();
  });

  it('marks a refused N-run card as refused, with no verdict badge for it', async () => {
    listRunsMock.mockResolvedValue({ runs: [] });
    diffMock.mockImplementation(async (_base: string, other: string) => {
      if (other === 'SAME') return NO_DIFFERENCES;
      throw httpError(403, 'run belongs to another tenant');
    });
    render(<DiffTab initialIds={['BASE', 'SAME', 'FOREIGN']} />);
    await screen.findByText(/Error: Access refused \(run belongs to another tenant\)/);
    // Only the comparison that ran carries a verdict; the refused one has none.
    await waitFor(() => expect(document.querySelectorAll('[data-verdict]')).toHaveLength(1));
    expect(document.querySelector('[data-verdict]')).toHaveAttribute('data-verdict', 'no_differences');
  });
});
