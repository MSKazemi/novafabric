/**
 * Search inside the stored text of runs from the Runs tab: what `nova search <text>`
 * does, over `GET /api/runs/search?scope=content`. Nothing is sent before the person
 * submits, a snippet is text and never HTML, and "no match" is never said where the
 * server reported that the index is partial or that the search could not run.
 */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import type { ContentSearchPage } from '@/lib/api';

const searchRunContent = vi.fn();

vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return {
    ...real,
    api: { ...real.api, searchRunContent: (...a: unknown[]) => searchRunContent(...a) },
  };
});

import ContentSearchEntry from '@/components/dashboard/tabs/runs/ContentSearchEntry';
import {
  failureOf,
  matchLocation,
  searchCommand,
  snippetParts,
} from '@/components/dashboard/tabs/runs/contentSearch';
import { ServeApiError } from '@/lib/api';

const MARKERS = ['«', '»'];

const page = (over: Partial<ContentSearchPage> = {}): ContentSearchPage => ({
  items: [
    {
      run_id: 'run-a',
      created_at: '2026-12-20T09:00:00+00:00',
      status: 'success',
      matches: [
        { stream: 'model-call-messages', ref: 'call-1', line_no: 4, snippet: '…the «api» «key» was sent to…' },
        { stream: 'trace', ref: 'trace.jsonl', line_no: null, snippet: 'no <b>markup</b> «api» here' },
      ],
      matches_truncated: false,
    },
    {
      run_id: 'run-b',
      created_at: null,
      status: null,
      matches: [{ stream: 'capsule-yaml', ref: 'capsule.yaml', line_no: 12, snippet: '«api» «key»' }],
      matches_truncated: true,
      seal_invalid: true,
    },
  ],
  next_cursor: null,
  total_approx: 2,
  truncated: false,
  snippet_markers: MARKERS,
  incomplete: false,
  partly_indexed: { total: 0, run_ids: [] },
  ...over,
});

const onOpenRun = vi.fn();

// The panel is loaded when first opened. Loaded once here, so that no test waits for it:
// on a busy machine the first load takes longer than a test's wait.
beforeAll(async () => {
  await import('@/components/dashboard/tabs/runs/ContentSearchPanel');
}, 60_000);

beforeEach(() => {
  searchRunContent.mockReset();
  onOpenRun.mockReset();
});
afterEach(cleanup);

/** The entry, opened. */
async function openPanel() {
  render(<ContentSearchEntry onOpenRun={onOpenRun} />);
  fireEvent.click(screen.getByRole('button', { name: 'Search inside runs' }));
  return screen.findByRole('dialog', { name: /Search inside runs/ }, { timeout: 15_000 });
}

async function submit(dialog: HTMLElement, text: string) {
  fireEvent.change(within(dialog).getByLabelText('Text'), { target: { value: text } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Search' }));
}

describe('the pieces of a snippet', () => {
  it('splits a snippet at the markers the server names', () => {
    expect(snippetParts('…the «api» «key» was', MARKERS)).toEqual([
      { text: '…the ', hit: false },
      { text: 'api', hit: true },
      { text: ' ', hit: false },
      { text: 'key', hit: true },
      { text: ' was', hit: false },
    ]);
  });

  it('keeps a marker without its pair as text', () => {
    expect(snippetParts('a «b', MARKERS)).toEqual([{ text: 'a «b', hit: false }]);
    expect(snippetParts('a» b', MARKERS)).toEqual([{ text: 'a» b', hit: false }]);
  });

  it('marks nothing when the server names no markers', () => {
    expect(snippetParts('a «b» c', undefined)).toEqual([{ text: 'a «b» c', hit: false }]);
    expect(snippetParts('a «b» c', ['', ''])).toEqual([{ text: 'a «b» c', hit: false }]);
  });

  it('names where a match is, with the line only when there is one', () => {
    expect(matchLocation({ stream: 'trace', ref: 'trace.jsonl', line_no: 12, snippet: '' })).toBe('trace:trace.jsonl:12');
    expect(matchLocation({ stream: 'trace', ref: 'trace.jsonl', line_no: null, snippet: '' })).toBe('trace:trace.jsonl');
  });
});

describe('the command line of the same search', () => {
  it('quotes the text and leaves out what was not set', () => {
    expect(searchCommand({ text: 'api key', limit: 20, since: '', until: '', status: '' })).toBe("nova search 'api key'");
  });

  it('adds the limit, the dates and the status that were set', () => {
    expect(searchCommand({ text: 'key', limit: 50, since: '2026-12-01', until: '2026-12-24', status: 'failure' })).toBe(
      'nova search key --limit 50 --since 2026-12-01 --until 2026-12-24T23:59:59.999999 --status failure',
    );
  });

  it('puts a text that starts with a dash after --', () => {
    expect(searchCommand({ text: '-rf', limit: 20, since: '', until: '', status: '' })).toBe('nova search -- -rf');
  });

  it('shows a gap for an empty text', () => {
    expect(searchCommand({ text: '  ', limit: 20, since: '', until: '', status: '' })).toBe('nova search <text>');
  });
});

describe('what a failed search is', () => {
  it('tells a refused query, a missing index, a refused token and another failure apart', () => {
    expect(failureOf(new ServeApiError(400, 'content query failed')).kind).toBe('query');
    expect(failureOf(new ServeApiError(501, 'FTS5 is not available')).kind).toBe('no-index');
    expect(failureOf(new ServeApiError(403, 'the token lacks the read scope')).kind).toBe('refused');
    expect(failureOf(new ServeApiError(500, 'boom')).kind).toBe('failed');
    expect(failureOf(new TypeError('Failed to fetch')).kind).toBe('failed');
  });

  it('gives the server message in each text', () => {
    expect(failureOf(new ServeApiError(400, 'content query failed')).text).toBe(
      'The server refused this query: content query failed.',
    );
    expect(failureOf(new ServeApiError(501, 'FTS5 is not available')).text).toContain(
      'This server cannot search the text of runs',
    );
    expect(failureOf(new ServeApiError(403, 'no read scope')).text).toBe(
      'This token may not search the text of runs (no read scope).',
    );
    expect(failureOf(new ServeApiError(500, 'boom')).text).toBe(
      'The search failed: boom. Nothing is shown, and that does not mean the text is absent.',
    );
  });
});

describe('the Search inside runs panel', () => {
  it('sends nothing before the person submits, and cannot submit an empty text', async () => {
    const dialog = await openPanel();
    expect(within(dialog).getByRole('button', { name: 'Search' })).toBeDisabled();
    fireEvent.change(within(dialog).getByLabelText('Text'), { target: { value: '   ' } });
    expect(within(dialog).getByRole('button', { name: 'Search' })).toBeDisabled();
    expect(searchRunContent).not.toHaveBeenCalled();
  });

  it('sends the text, the limit and only the filters that were set', async () => {
    searchRunContent.mockResolvedValue(page());
    const dialog = await openPanel();
    fireEvent.change(within(dialog).getByLabelText('Status'), { target: { value: 'failure' } });
    fireEvent.change(within(dialog).getByLabelText('From'), { target: { value: '2026-12-01' } });
    fireEvent.change(within(dialog).getByLabelText('To'), { target: { value: '2026-12-24' } });
    await submit(dialog, '  api key ');
    await within(dialog).findByText('run-a');
    expect(searchRunContent).toHaveBeenCalledTimes(1);
    expect(searchRunContent.mock.calls[0][0]).toEqual({
      q: 'api key', limit: 20, status: 'failure', since: '2026-12-01', until: '2026-12-24T23:59:59.999999',
    });
    expect(searchRunContent.mock.calls[0][1]).toBeInstanceOf(AbortSignal);
  });

  it('shows each run with its matches, the matched words marked', async () => {
    searchRunContent.mockResolvedValue(page());
    const dialog = await openPanel();
    await submit(dialog, 'api key');
    const first = (await within(dialog).findByText('run-a')).closest('li') as HTMLElement;
    expect(within(first).getByRole('link', { name: 'Open run run-a' }).getAttribute('href')).toContain('tab=runs&run=run-a');
    expect(first.textContent).toContain('2026-12-20 09:00:00 UTC');
    expect(first.textContent).toContain('success');
    expect(first.textContent).toContain('model-call-messages:call-1:4');
    expect(first.textContent).toContain('trace:trace.jsonl');
    const marked = [...first.querySelectorAll('mark')].map((m) => m.textContent);
    expect(marked).toEqual(['api', 'key', 'api']);
    expect(within(dialog).getByText('2 runs match.')).toBeTruthy();
  });

  it('shows a snippet as text, never as markup', async () => {
    searchRunContent.mockResolvedValue(page());
    const dialog = await openPanel();
    await submit(dialog, 'api');
    const first = (await within(dialog).findByText('run-a')).closest('li') as HTMLElement;
    expect(first.querySelector('b')).toBeNull();
    expect(first.textContent).toContain('no <b>markup</b> api here');
  });

  it('says so for a run without a time or status, with more matches than shown, or with a failed seal check', async () => {
    searchRunContent.mockResolvedValue(page());
    const dialog = await openPanel();
    await submit(dialog, 'api');
    const second = (await within(dialog).findByText('run-b')).closest('li') as HTMLElement;
    expect(second.textContent).toContain('time not recorded');
    expect(second.textContent).toContain('status not recorded');
    expect(within(second).getByText('This run has more matches than the ones shown.')).toBeTruthy();
    expect(within(second).getByText('seal invalid')).toBeTruthy();
  });

  it('says when more runs matched than the limit', async () => {
    searchRunContent.mockResolvedValue(page({ truncated: true }));
    const dialog = await openPanel();
    await submit(dialog, 'api');
    expect(await within(dialog).findByText(/More runs match than the 20 shown/)).toBeTruthy();
    expect(within(dialog).queryByText('2 runs match.')).toBeNull();
  });

  it('says that runs are only partly indexed, so a missing match is not read as absent', async () => {
    searchRunContent.mockResolvedValue(page({
      items: [], total_approx: 0, incomplete: true, partly_indexed: { total: 23, run_ids: ['run-x', 'run-y'] },
    }));
    const dialog = await openPanel();
    await submit(dialog, 'api');
    const note = await within(dialog).findByRole('note', { name: 'Partly indexed runs' });
    expect(note.textContent).toContain('23 runs within these filters are only partly in the index');
    expect(note.textContent).toContain('run-x');
    expect(note.textContent).toContain('and 21 more');
    expect(within(dialog).getByText('No match in the indexed text.')).toBeTruthy();
    expect(within(dialog).queryByText('No run matches.')).toBeNull();
  });

  it('says plainly when nothing matched and the index is whole', async () => {
    searchRunContent.mockResolvedValue(page({ items: [], total_approx: 0 }));
    const dialog = await openPanel();
    await submit(dialog, 'api');
    expect(await within(dialog).findByText('No run matches.')).toBeTruthy();
    expect(within(dialog).queryByRole('note', { name: 'Partly indexed runs' })).toBeNull();
  });

  it.each([
    [new ServeApiError(400, 'content query failed'), 'The server refused this query: content query failed.'],
    [new ServeApiError(501, 'FTS5 is not available'), 'This server cannot search the text of runs'],
    [new ServeApiError(403, 'no read scope'), 'This token may not search the text of runs (no read scope).'],
    [new ServeApiError(500, 'boom'), 'The search failed: boom.'],
  ])('names a failure and shows no result and no "no match": %s', async (error, text) => {
    searchRunContent.mockRejectedValue(error);
    const dialog = await openPanel();
    await submit(dialog, 'api');
    const alert = await within(dialog).findByRole('alert');
    expect(alert.textContent).toContain(text);
    expect(within(dialog).queryByText('No run matches.')).toBeNull();
    expect(within(dialog).queryByText('No match in the indexed text.')).toBeNull();
  });

  it('drops the answer of an older search and cancels its request', async () => {
    let answerFirst: (p: ContentSearchPage) => void = () => {};
    searchRunContent
      .mockImplementationOnce(() => new Promise<ContentSearchPage>((resolve) => { answerFirst = resolve; }))
      .mockResolvedValueOnce(page({ items: [page().items[1]], total_approx: 1 }));
    const dialog = await openPanel();
    await submit(dialog, 'first');
    await submit(dialog, 'second');
    await within(dialog).findByText('run-b');
    expect((searchRunContent.mock.calls[0][1] as AbortSignal).aborted).toBe(true);
    await act(async () => { answerFirst(page()); });
    expect(within(dialog).queryByText('run-a')).toBeNull();
    expect(within(dialog).getByText('run-b')).toBeTruthy();
  });

  it('says that it is searching, and for which text the results are', async () => {
    let answer: (p: ContentSearchPage) => void = () => {};
    searchRunContent.mockImplementationOnce(() => new Promise<ContentSearchPage>((resolve) => { answer = resolve; }));
    const dialog = await openPanel();
    await submit(dialog, 'api key');
    expect(within(dialog).getByRole('status').textContent).toContain('Searching');
    await act(async () => { answer(page()); });
    await within(dialog).findByText('run-a');
    // The field changed after the search: the results still say which text they are for.
    fireEvent.change(within(dialog).getByLabelText('Text'), { target: { value: 'other' } });
    expect(within(dialog).getByTestId('content-search-for').textContent).toContain('api key');
  });

  it('shows the command line of the search in the form', async () => {
    const dialog = await openPanel();
    fireEvent.change(within(dialog).getByLabelText('Text'), { target: { value: 'api key' } });
    expect(within(dialog).getByTestId('content-search-command').textContent).toBe("nova search 'api key'");
  });

  it('opens a run from a result, and keeps the results for the next opening', async () => {
    searchRunContent.mockResolvedValue(page());
    const dialog = await openPanel();
    await submit(dialog, 'api');
    fireEvent.click(await within(dialog).findByRole('link', { name: 'Open run run-a' }));
    expect(onOpenRun).toHaveBeenCalledWith('run-a');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

    fireEvent.click(screen.getByRole('button', { name: 'Search inside runs' }));
    const again = await screen.findByRole('dialog', { name: /Search inside runs/ });
    expect(within(again).getByText('run-a')).toBeTruthy();
    expect((within(again).getByLabelText('Text') as HTMLInputElement).value).toBe('api');
    expect(searchRunContent).toHaveBeenCalledTimes(1);
  });

  it('leaves a click with a modifier key to the browser', async () => {
    searchRunContent.mockResolvedValue(page());
    const dialog = await openPanel();
    await submit(dialog, 'api');
    fireEvent.click(await within(dialog).findByRole('link', { name: 'Open run run-a' }), { ctrlKey: true });
    expect(onOpenRun).not.toHaveBeenCalled();
    expect(screen.getByRole('dialog')).toBeTruthy();
  });
});
