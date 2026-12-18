/**
 * Issue #270 — the N-run compare against a server that limits comparisons at once.
 *
 * - One `/api/diff` request at a time, whatever the number of runs.
 * - "Busy" (503 with Retry-After) is asked again after the wait the server names,
 *   a bounded number of times; any other failure is shown at once.
 * - Leaving the N-run view, or the tab, sends no further request.
 */
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import DiffTab from '@/components/dashboard/tabs/DiffTab';
import { BUSY_ATTEMPTS } from '@/lib/askWhenFree';

const { diffMock, listRunsMock } = vi.hoisted(() => ({ diffMock: vi.fn(), listRunsMock: vi.fn() }));
vi.mock('@/lib/api', () => ({
  api: {
    diff: diffMock,
    listRuns: listRunsMock,
    getRun: vi.fn().mockRejectedValue(new Error('not mocked')),
  },
}));

const NO_DIFFERENCES = {
  report: { env_changes: [], model_call_pairs: [], tool_call_pairs: [], output_changes: [] },
  summary: { changed: 0, added: 0, removed: 0 },
  has_changes: false,
  skipped_malformed_lines: { a: { model_calls: 0, tool_calls: 0 }, b: { model_calls: 0, tool_calls: 0 } },
};

const busy = () => Object.assign(new Error('Not compared: the API limit is reached'), { status: 503, retryAfterS: 5 });

const IDS = ['BASE', 'ONE', 'TWO', 'THREE', 'FOUR'];

/** Run pending promises and any timer due within *ms*. */
const pass = (ms = 0) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const asked = () => diffMock.mock.calls.map(([, other]) => other);
const verdicts = () => document.querySelectorAll('[data-verdict]').length;

beforeEach(() => {
  vi.useFakeTimers();
  listRunsMock.mockResolvedValue({ runs: [] });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  diffMock.mockReset();
  listRunsMock.mockReset();
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState({}, '', '/');
});

/** Every request is answered by hand. */
function byHand() {
  const open: Array<(value: unknown) => void> = [];
  diffMock.mockImplementation(() => new Promise(resolve => { open.push(resolve); }));
  return async (i: number) => {
    await act(async () => { open[i](NO_DIFFERENCES); });
    await pass();
  };
}

describe('DiffTab N-run compare', () => {
  it('sends one comparison at a time and shows each answer as it arrives', async () => {
    const answer = byHand();
    render(<DiffTab initialIds={IDS} />);
    await pass();
    expect(asked()).toEqual(['ONE']);

    await answer(0);
    expect(asked()).toEqual(['ONE', 'TWO']);
    expect(verdicts()).toBe(1);

    await answer(1);
    await answer(2);
    await answer(3);
    expect(asked()).toEqual(['ONE', 'TWO', 'THREE', 'FOUR']);
    expect(verdicts()).toBe(4);
  });

  it('asks a busy server again after the wait it names, then goes on', async () => {
    diffMock.mockResolvedValue(NO_DIFFERENCES);
    diffMock.mockRejectedValueOnce(busy());
    render(<DiffTab initialIds={IDS} />);
    await pass();
    expect(asked()).toEqual(['ONE']);

    await pass(4999);
    expect(asked()).toEqual(['ONE']);

    await pass(1);
    expect(asked()).toEqual(['ONE', 'ONE', 'TWO', 'THREE', 'FOUR']);
    expect(verdicts()).toBe(4);
    expect(screen.queryByText(/Error:/)).toBeNull();
  });

  it('gives up on a server that stays busy and shows what it said', async () => {
    diffMock.mockRejectedValue(busy());
    render(<DiffTab initialIds={['BASE', 'ONE', 'TWO']} />);
    await pass();
    await pass(5000 * (BUSY_ATTEMPTS - 1));
    expect(asked().filter(id => id === 'ONE')).toHaveLength(BUSY_ATTEMPTS);
    expect(screen.getByText(/Error: Not compared: the API limit is reached/)).toBeInTheDocument();
  });

  it('does not ask again after any other failure', async () => {
    diffMock.mockResolvedValue(NO_DIFFERENCES);
    diffMock.mockRejectedValueOnce(Object.assign(new Error('unavailable'), { status: 503 }));
    render(<DiffTab initialIds={['BASE', 'ONE', 'TWO']} />);
    await pass();
    await pass(60_000);
    expect(asked()).toEqual(['ONE', 'TWO']);
    expect(screen.getByText(/Error: unavailable/)).toBeInTheDocument();
    expect(verdicts()).toBe(1);
  });

  it('sends nothing more once the N-run view is left', async () => {
    const answer = byHand();
    render(<DiffTab initialIds={IDS} />);
    await pass();
    fireEvent.click(screen.getByRole('button', { name: /2-run mode/ }));
    await answer(0);
    expect(asked()).toEqual(['ONE']);
  });

  it('sends nothing more once the tab is left while waiting for a busy server', async () => {
    diffMock.mockRejectedValue(busy());
    const view = render(<DiffTab initialIds={IDS} />);
    await pass();
    view.unmount();
    await pass(60_000);
    expect(asked()).toEqual(['ONE']);
  });

  it('drops the earlier comparison when other runs are pushed in', async () => {
    const answer = byHand();
    const view = render(<DiffTab initialIds={IDS} />);
    await pass();
    view.rerender(<DiffTab initialIds={['BASE', 'FIVE', 'SIX']} />);
    await pass();
    await answer(0);
    expect(asked()).toEqual(['ONE', 'FIVE']);
    expect(verdicts()).toBe(0);
  });
});
