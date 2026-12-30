/**
 * A filter change never closes the open run or moves its selected event. When the
 * filtered list does not hold that run, the detail says so: as a fact when the whole
 * filtered list is loaded, and as a possibility when more runs could still be listed.
 */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const run = (id: string) => ({
  run_id: id, status: id === 'A' ? 'error' : 'success', created_at: '2026-09-20T00:00:00Z', finished_at: null,
  duration_ms: 5, exit_code: 0, model_call_count: 0, tool_call_count: 3, mutating_tool_count: 0,
  command: ['python', id], novafabric_version: null, capsule_path: `/c/${id}`,
});
const page = (ids: string[], next_cursor: string | null = null) =>
  ({ items: ids.map(run), next_cursor, total_approx: ids.length });
const filterResult = (ids: string[], over: object = {}) => ({
  items: ids.map(run), matched: ids.length, truncated: false, complete: true, incomplete_reasons: [],
  scope: 'node', cli_equivalent: 'nova query', ...over,
});
const searchRuns = vi.fn();
const filterRuns = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    searchRuns: (q: unknown) => searchRuns(q),
    filterRuns: (q: unknown) => filterRuns(q),
    getRun: async (id: string) => ({
      run_id: id, capsule_path: `/c/${id}`, manifest: { run_id: id }, trace: [], model_calls: [],
      tool_calls: ['T1', 'T2', 'T3'].map((t, i) => ({
        tool_call_id: t, tool_name: `${id}_${t}`, status: t === 'T2' ? 'error' : 'success',
        started_at: `2026-09-20T00:00:0${i}Z`, duration_ms: 1,
      })),
      lineage: [], assets: [], inputs: [], outputs: [],
    }),
    suggestFilterValues: async () => ({ dimension: '', values: [], truncated: false, since: '', until: '' }),
  },
  FILTER_DIMENSIONS: ['status', 'model'],
  getConnection: () => ({ token: null, base: '' }),
  openManagedRunStream: () => ({ close: () => {} }),
  ServeApiError: class ServeApiError extends Error {},
}));

import RunsTab from '@/components/dashboard/tabs/RunsTab';

const HIDDEN = /The current filter hides this run/;
const MAYBE = /not among the runs loaded with the current filter/;
const chip = (name: string) =>
  within(screen.getByRole('group', { name: 'Run status' })).getByRole('button', { name });
const row = (id: string) => document.querySelector(`[data-run-row="${id}"]`);
const selectedEvent = () => within(screen.getByRole('listbox', { name: 'Run events in recorded order' }))
  .getByRole('option', { selected: true }).textContent;
const notice = () => screen.queryByText(HIDDEN) ?? screen.queryByText(MAYBE);

async function open(query = '') {
  window.history.pushState({}, '', `/dashboard?tab=runs&run=A&view=events${query}`);
  render(<RunsTab onFlash={() => {}} refreshTick={0} />);
  await waitFor(() => expect(selectedEvent()).toContain('A_T2'));
}

beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
  searchRuns.mockReset().mockImplementation(async (q: { status?: string }) =>
    page(q.status === 'success' ? ['B'] : q.status === 'error' ? ['A'] : q.status ? [] : ['A', 'B']));
  filterRuns.mockReset().mockResolvedValue(filterResult(['B']));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const events = () => screen.getByRole('listbox', { name: 'Run events in recorded order' });
const param = (key: string) => new URLSearchParams(window.location.search).get(key);
async function travel(step: 'back' | 'forward') {
  await act(async () => {
    const arrived = new Promise(done => window.addEventListener('popstate', done, { once: true }));
    window.history[step]();
    await arrived;
  });
}

describe('the open run and a filter change', () => {
  it('keeps an event chosen with j through a filter change, Back and Forward', async () => {
    await open();
    fireEvent.keyDown(events(), { key: 'j' });
    await waitFor(() => expect(selectedEvent()).toContain('A_T3'));

    fireEvent.click(chip('success'));
    expect(await screen.findByText(HIDDEN)).toBeTruthy();
    expect([selectedEvent()?.includes('A_T3'), param('event')]).toEqual([true, 'tool:T3']);

    await travel('back');
    await waitFor(() => expect(notice()).toBeNull());
    expect([selectedEvent()?.includes('A_T3'), param('status'), param('event')]).toEqual([true, null, 'tool:T3']);

    await travel('forward');
    expect(await screen.findByText(HIDDEN)).toBeTruthy();
    expect([selectedEvent()?.includes('A_T3'), param('status'), param('event')]).toEqual([true, 'success', 'tool:T3']);
  });

  it('keeps the first failed event selected and says nothing while the run is listed', async () => {
    await open();
    fireEvent.click(chip('error'));
    await waitFor(() => expect(row('B')).toBeNull());
    expect(row('A')).toBeTruthy();
    expect(selectedEvent()).toContain('A_T2');
    expect(notice()).toBeNull();
  });

  it('says that the status filter hides the run, and stops when it is cleared', async () => {
    await open('&event=tool:T2');
    fireEvent.click(chip('success'));
    expect(await screen.findByText(HIDDEN)).toBeTruthy();
    expect(selectedEvent()).toContain('A_T2');
    fireEvent.click(chip('all'));
    await waitFor(() => expect(notice()).toBeNull());
  });

  it('says that the filter bar hides the run', async () => {
    await open('&f=status:success');
    expect(await screen.findByText(HIDDEN)).toBeTruthy();
    expect(selectedEvent()).toContain('A_T2');
  });

  it('does not claim that the filter hides a run that may be further down', async () => {
    searchRuns.mockImplementation(async (q: { status?: string }) => page(['B'], q.status ? 'more' : null));
    await open('&status=error');
    expect(await screen.findByText(MAYBE)).toBeTruthy();
    expect(screen.queryByText(HIDDEN)).toBeNull();
  });

  it('does not claim it of a filter result that is cut or incomplete', async () => {
    filterRuns.mockResolvedValue(filterResult(['B'], { truncated: true }));
    await open('&f=status:success');
    expect(await screen.findByText(MAYBE)).toBeTruthy();
    cleanup();
    filterRuns.mockResolvedValue(filterResult(['B'], { complete: false, incomplete_reasons: ['one unread'] }));
    await open('&f=status:success');
    expect(await screen.findByText(MAYBE)).toBeTruthy();
  });

  it('says nothing without a filter: the run is only not loaded', async () => {
    searchRuns.mockImplementation(async (q: { status?: string }) => page(q.status ? [] : ['B'], 'more'));
    await open();
    expect(row('B')).toBeTruthy();
    expect(notice()).toBeNull();
  });

  it('says nothing about a filter whose answer is not there yet, or failed', async () => {
    let fail: (e: Error) => void = () => {};
    await open();
    // The unfiltered list, still on screen, does not hold the run.
    searchRuns.mockImplementation((q: { status?: string }) => (q.status === 'error'
      ? new Promise((_, reject) => { fail = reject; }) : Promise.resolve(page(q.status ? [] : ['B']))));
    fireEvent.click(screen.getByRole('button', { name: /refresh/ }));
    await waitFor(() => expect(row('A')).toBeNull());
    fireEvent.click(chip('error'));
    expect(notice()).toBeNull();
    fail(new Error('502 Bad Gateway'));
    expect(await screen.findByText(/Loading runs failed/)).toBeTruthy();
    expect(notice()).toBeNull();
  });
});
