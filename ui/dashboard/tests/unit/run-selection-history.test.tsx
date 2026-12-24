/**
 * Opening another run or event is a history entry: Back and Forward return to
 * it with the selection and the focus. Stepping with the keys and typing a date
 * add one entry, not one per step. On a narrow screen the Runs view shows the
 * list or the open run, and focus moves with the step between them.
 */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const run = (id: string) => ({
  run_id: id, status: 'success', created_at: `2026-09-20T00:00:0${id.charCodeAt(0) - 65}Z`, finished_at: null,
  duration_ms: 5, exit_code: 0, model_call_count: 0, tool_call_count: 3, mutating_tool_count: 0,
  command: ['python', id], novafabric_version: null, capsule_path: `/c/${id}`,
});
const capsuleOf = (id: string) => ({
  run_id: id, capsule_path: `/c/${id}`,
  manifest: { run_id: id, ...(id === 'B' ? { capsule_type: 'worker', parent_run_id: 'A' } : {}) },
  trace: [{ span_id: 'S', name: 'root', started_at: '2026-09-20T00:00:00Z', duration_ms: 9 }], model_calls: [],
  tool_calls: ['T1', 'T2', 'T3', 'T4'].map((t, i) => ({
    tool_call_id: `${id}${t}`, tool_name: `${id}_${t}`, status: 'success', started_at: `2026-09-20T00:00:0${i}Z`, duration_ms: 1,
  })),
  lineage: [], assets: [], inputs: [], outputs: [],
});
const getRun = vi.fn(async (id: string) => capsuleOf(id));
const deleteRun = vi.fn(async () => ({ deleted: true }));

vi.mock('@/lib/api', () => ({
  api: {
    // Newest first: the list reads C, B, A.
    searchRuns: async (q: { status?: string }) => (q.status
      ? { items: [], next_cursor: null, total_approx: 0 }
      : { items: [run('C'), run('B'), run('A')], next_cursor: null, total_approx: 3 }),
    getRun: (id: string) => getRun(id),
    deleteRun: () => deleteRun(),
    suggestFilterValues: async () => ({ dimension: '', values: [], truncated: false, since: '', until: '' }),
  },
  FILTER_DIMENSIONS: ['status', 'model'],
  getConnection: () => ({ token: null, base: '' }),
  openManagedRunStream: () => ({ close: () => {} }),
  ServeApiError: class ServeApiError extends Error {},
}));

import RunsTab from '@/components/dashboard/tabs/RunsTab';
import { endUrlBrowse, writeUrlParams } from '@/lib/useUrlState';

const row = (id: string) => document.querySelector<HTMLElement>(`[data-run-row="${id}"]`)!;
const param = (key: string) => new URLSearchParams(window.location.search).get(key);
const list = () => screen.getByRole('listbox', { name: 'Run events in recorded order' });
const selectedEvent = () => within(list()).getByRole('option', { selected: true }).textContent;
const detail = () => screen.getByRole('region', { name: 'Run detail' });

async function open(query: string) {
  // Pushed, so that no entry an earlier test went back from is still ahead.
  window.history.pushState({}, '', `/dashboard?tab=runs${query}`);
  render(<main id="main-content" tabIndex={-1}><RunsTab onFlash={() => {}} refreshTick={0} /></main>);
  await waitFor(() => expect(row('A')).toBeTruthy());
  if (query.includes('view=events')) await waitFor(() => expect(list()).toBeTruthy());
}
/** The user puts focus on a control and activates it. */
function press(el: HTMLElement) {
  el.focus();
  fireEvent.click(el);
}
async function travel(step: 'back' | 'forward') {
  await act(async () => {
    const arrived = new Promise(done => window.addEventListener('popstate', done, { once: true }));
    window.history[step]();
    await arrived;
  });
}
function narrowScreen() {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query === '(max-width: 1023px)', media: query, addEventListener: () => {}, removeEventListener: () => {},
  }));
}

beforeEach(() => {
  vi.clearAllMocks();
  // jsdom has no layout; the virtual list draws its rows only in a box with a size.
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('choosing a run or an event is a history entry', () => {
  it('returns to the earlier run and its event, with focus on its row', async () => {
    await open('&run=A&view=events&event=tool:AT3');
    const before = window.history.length;
    press(row('B'));
    await waitFor(() => expect(selectedEvent()).toContain('B_T1'));
    expect([param('run'), param('event'), window.history.length]).toEqual(['B', null, before + 1]);

    await travel('back');
    await waitFor(() => expect(selectedEvent()).toContain('A_T3'));
    expect([param('run'), param('event')]).toEqual(['A', 'tool:AT3']);
    await waitFor(() => expect(document.activeElement).toBe(row('A')));

    await travel('forward');
    await waitFor(() => expect(selectedEvent()).toContain('B_T1'));
    await waitFor(() => expect(document.activeElement).toBe(row('B')));
  });

  it('returns to the earlier event and keeps focus on the event list', async () => {
    await open('&run=A&view=events');
    const before = window.history.length;
    list().focus();
    fireEvent.click(within(list()).getByText('A_T2'));
    fireEvent.click(within(list()).getByText('A_T4'));
    expect(window.history.length).toBe(before + 2);
    // The event that is open already is not a new choice.
    fireEvent.click(within(list()).getByText('A_T4'));
    expect(window.history.length).toBe(before + 2);

    await travel('back');
    await waitFor(() => expect(selectedEvent()).toContain('A_T2'));
    expect(document.activeElement).toBe(list());
    await travel('back');
    expect(param('event')).toBeNull();
    await travel('forward');
    await waitFor(() => expect(selectedEvent()).toContain('A_T2'));
  });

  it('goes on to the event list when Back replaces the run that held focus', async () => {
    await open('&run=A&view=events&event=tool:AT2');
    press(row('B'));
    await waitFor(() => expect(selectedEvent()).toContain('B_T1'));
    list().focus();
    await travel('back');
    await waitFor(() => expect(selectedEvent()).toContain('A_T2'));
    await waitFor(() => expect(document.activeElement).toBe(list()));
  });

  it('leaves focus where the user is typing', async () => {
    await open('&run=A&view=events');
    press(row('B'));
    await waitFor(() => expect(selectedEvent()).toContain('B_T1'));
    const search = screen.getByPlaceholderText(/Search run_id/);
    search.focus();
    await travel('back');
    await waitFor(() => expect(selectedEvent()).toContain('A_T1'));
    expect(document.activeElement).toBe(search);
  });

  it('moves focus to the detail when a run is opened from inside it', async () => {
    await open('&run=B&view=events');
    await waitFor(() => expect(selectedEvent()).toContain('B_T1'));
    press(screen.getByRole('button', { name: /A… ↑/ }));
    await waitFor(() => expect(selectedEvent()).toContain('A_T1'));
    expect(document.activeElement).toBe(detail());
  });

  it('moves focus with the selection between the calls of the trace', async () => {
    await open('&run=A&view=trace');
    const call = async (name: string) => (await screen.findAllByRole('button')).find(b => b.textContent?.includes(name))!;
    await waitFor(async () => expect(await call('A_T2')).toBeTruthy());
    press(await call('A_T2'));
    press(await call('A_T4'));
    expect(param('event')).toBe('tool:AT4');
    await travel('back');
    expect(param('event')).toBe('tool:AT2');
    await waitFor(() => expect(document.activeElement?.textContent).toContain('A_T2'));
  });

  it('closes the run as an entry too, and Back opens it again', async () => {
    await open('&run=B&view=events&event=tool:BT2');
    list().focus();
    fireEvent.keyDown(list(), { key: 'Escape' });
    await waitFor(() => expect(document.activeElement).toBe(row('B')));
    expect(param('run')).toBeNull();
    await travel('back');
    await waitFor(() => expect(selectedEvent()).toContain('B_T2'));
  });

  it('gives focus to the main region when the row of the closed run is listed but never drawn', async () => {
    // A list box without a height draws no row.
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(0);
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(0);
    window.history.pushState({}, '', '/dashboard?tab=runs&run=B&view=events');
    render(<main id="main-content" tabIndex={-1}><RunsTab onFlash={() => {}} refreshTick={0} /></main>);
    await waitFor(() => expect(list()).toBeTruthy());
    list().focus();
    fireEvent.keyDown(list(), { key: 'Escape' });
    await waitFor(() => expect(document.activeElement).toBe(document.getElementById('main-content')), { timeout: 5000 });
    expect(row('B')).toBeNull();
  });

  it('adds nothing for a link opened as it is', async () => {
    window.history.pushState({}, '', '/dashboard');
    const before = window.history.length;
    await open('&run=A&view=events&event=tool:AT2');
    expect(window.history.length).toBe(before + 1); // the one open() itself adds
  });
});

describe('stepping through many values is one entry', () => {
  it('keeps one entry for the arrow keys, after the event that was chosen', async () => {
    await open('&run=A&view=events');
    fireEvent.click(within(list()).getByText('A_T1'));
    const before = window.history.length;
    for (const key of ['ArrowDown', 'j', 'End', 'ArrowUp']) fireEvent.keyDown(list(), { key });
    expect([param('event'), window.history.length]).toEqual(['tool:AT3', before + 1]);
    // A click ends the series: the event the keys stopped at stays reachable.
    fireEvent.click(within(list()).getByText('A_T4'));
    expect(window.history.length).toBe(before + 2);
    await travel('back');
    await waitFor(() => expect(selectedEvent()).toContain('A_T3'));
    await travel('back');
    await waitFor(() => expect(selectedEvent()).toContain('A_T1'));
  });

  it('keeps one entry for j and k through the runs', async () => {
    await open('');
    const before = window.history.length;
    for (const key of ['j', 'j', 'j', 'k']) fireEvent.keyDown(document.body, { key });
    expect([param('run'), window.history.length]).toEqual(['B', before + 1]);
    await travel('back');
    expect(param('run')).toBeNull();
  });

  it('keeps one entry for a date being typed, and a new one after leaving the field', async () => {
    await open('');
    const before = window.history.length;
    const from = screen.getByLabelText('From');
    from.focus();
    for (const value of ['0002-09-20', '0020-09-20', '0202-09-20', '2026-09-20']) fireEvent.change(from, { target: { value } });
    expect([param('since'), window.history.length]).toEqual(['2026-09-20', before + 1]);
    fireEvent.blur(from);
    fireEvent.click(screen.getByRole('button', { name: 'Clear' }));
    expect([param('since'), window.history.length]).toEqual([null, before + 2]);
    await travel('back');
    expect(param('since')).toBe('2026-09-20');
  });

  it('adds nothing for the search text', async () => {
    await open('');
    const before = window.history.length;
    const search = screen.getByPlaceholderText(/Search run_id/);
    for (const value of ['py', 'python']) {
      fireEvent.change(search, { target: { value } });
      fireEvent.keyDown(search, { key: 'Enter' });
    }
    await waitFor(() => expect(param('q')).toBe('python'));
    expect(window.history.length).toBe(before);
  });
});

describe('writeUrlParams', () => {
  it('compares values, not their escapes, and keeps other state when a series ends', () => {
    window.history.pushState({}, '', '/dashboard?event=tool:T1');
    const before = window.history.length;
    writeUrlParams({ event: 'tool:T1' }, 'push');
    expect(window.history.length).toBe(before);
    writeUrlParams({ event: 'tool:T2' }, { browse: 'event' });
    writeUrlParams({ run: 'R' }, { browse: 'run' });
    expect(window.history.length).toBe(before + 2);
    window.history.replaceState({ ...window.history.state, kept: 1 }, '');
    endUrlBrowse();
    expect(window.history.state).toEqual({ kept: 1 });
  });
});

describe('deleting the open run', () => {
  it('leaves no entry that opens it', async () => {
    await open('&run=B');
    const before = window.history.length;
    fireEvent.click(document.querySelector<HTMLElement>('[data-run-row="B"]')!.closest('[data-index]')!
      .querySelector<HTMLElement>('button[title*="delete this capsule"]')!);
    const dialog = await screen.findByRole('dialog');
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: /Delete/ })); });
    await waitFor(() => expect(param('run')).toBeNull());
    expect(deleteRun).toHaveBeenCalled();
    expect(window.history.length).toBe(before);
  });
});

describe('on a narrow screen the list and the open run are two steps', () => {
  const listPanel = () => document.querySelector('[data-runs-list]')!;

  it('shows one of them, and focus goes to the run and back to its row', async () => {
    narrowScreen();
    await open('');
    expect(listPanel()).not.toHaveClass('max-lg:hidden');
    expect(detail()).toHaveClass('max-lg:hidden');

    press(row('B'));
    await waitFor(() => expect(document.activeElement).toBe(detail()));
    expect(listPanel()).toHaveClass('max-lg:hidden');
    expect(detail()).not.toHaveClass('max-lg:hidden');

    press(within(detail()).getByRole('button', { name: 'Back to runs' }));
    await waitFor(() => expect(document.activeElement).toBe(row('B')));
    expect(listPanel()).not.toHaveClass('max-lg:hidden');
  });

  it('does the same for the browser Back and Forward', async () => {
    narrowScreen();
    await open('');
    press(row('C'));
    await waitFor(() => expect(document.activeElement).toBe(detail()));
    await travel('back');
    await waitFor(() => expect(document.activeElement).toBe(row('C')));
    await travel('forward');
    await waitFor(() => expect(document.activeElement).toBe(detail()));
    expect(listPanel()).toHaveClass('max-lg:hidden');
  });

  it('falls back to the main region when the closed run is not in the list', async () => {
    narrowScreen();
    await open('&run=ELSEWHERE');
    await waitFor(() => expect(getRun).toHaveBeenCalledWith('ELSEWHERE'));
    press(within(detail()).getByRole('button', { name: 'Back to runs' }));
    await waitFor(() => expect(document.activeElement).toBe(document.getElementById('main-content')));
  });
});
