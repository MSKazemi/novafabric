/**
 * `GET /api/filter/runs`, read end to end (#796): the declared envelope through
 * `api.filterRuns` and `useFilteredRuns`. Only `fetch` is replaced.
 */
import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import FilterBar from '@/components/dashboard/tabs/runs/FilterBar';
import { useFilteredRuns } from '@/components/dashboard/tabs/runs/useFilteredRuns';
import { api, clearConnection, getConnection, setConnection } from '@/lib/api';

const run = (id: string) => ({
  run_id: id, status: 'error', created_at: '2026-12-01T00:00:00Z', finished_at: null, duration_ms: 5,
  exit_code: 1, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
  command: ['python'], novafabric_version: null, capsule_path: `/c/${id}`,
});

const answer = (over: Record<string, unknown> = {}) => ({
  filter: 'status:error', scope: 'node', where: 'status = error', cli_equivalent: 'nova query',
  matched: 1, truncated: false, complete: true, incomplete_reasons: [], since: '', until: '',
  items: [run('A')], ...over,
});

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>();

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal('fetch', fetchMock);
  setConnection('tok', 'http://serve.test');
});
afterEach(() => {
  vi.unstubAllGlobals();
  clearConnection();
});

const view = (filter = 'status:error') =>
  renderHook(
    props => useFilteredRuns({ filter: props.filter, scope: 'node', since: '', until: '', refreshTick: 0 }),
    { initialProps: { filter } },
  );

async function settled(filter?: string) {
  const hook = view(filter);
  await waitFor(() => expect(hook.result.current.loading).toBe(false));
  return hook.result.current;
}

const UNREADABLE = /answer to this filter could not be read/;

describe('the declared answer', () => {
  it('is read, with the token in the header and not in the URL', async () => {
    fetchMock.mockResolvedValue(json(answer()));
    const got = await settled();
    expect(got.error).toBeNull();
    expect(got.result).toEqual(answer());
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).not.toContain('tok');
    expect(new Headers(init?.headers).get('authorization')).toBe('Bearer tok');
  });

  it('is not asked for when the filter is empty', () => {
    view('');
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe('malformed data', () => {
  it.each([
    ['not JSON', () => new Response('<html>proxy</html>')],
    ['null', () => json(null)],
    ['a list', () => json([])],
    ['an empty object', () => json({})],
    ['items that are not a list', () => json(answer({ items: {} }))],
    ['a negative count', () => json(answer({ matched: -1 }))],
    ['a count that is text', () => json(answer({ matched: '1' }))],
    ['an unknown scope', () => json(answer({ scope: 'all' }))],
    ['no completeness', () => json(answer({ complete: undefined }))],
    ['no truncation flag', () => json(answer({ truncated: 'no' }))],
    ['a reason that is not text', () => json(answer({ incomplete_reasons: [1] }))],
    ['no CLI equivalent', () => json(answer({ cli_equivalent: null }))],
    ['a broken unusable block', () => json(answer({ unusable_capsules: { total: 1 } }))],
    ['a null unusable block', () => json(answer({ unusable_capsules: null }))],
  ])('%s is reported, never shown as a result', async (_name, respond) => {
    fetchMock.mockResolvedValue(respond());
    const got = await settled();
    expect(got.result).toBeNull();
    expect(got.error).toMatch(UNREADABLE);
  });
});

describe('refusals and failures', () => {
  it('401 that the probe confirms ends the session', async () => {
    fetchMock.mockImplementation(async () => json({ detail: 'bad token' }, 401));
    const got = await settled();
    expect(got.result).toBeNull();
    expect(got.error).toMatch(/HTTP 401.*session expired/);
    expect(getConnection().token).toBeNull();
  });

  it('401 from this route alone keeps the session', async () => {
    fetchMock.mockImplementation(async url =>
      url.includes('/api/version') ? json({}) : json({ detail: 'no' }, 401));
    const got = await settled();
    expect(got.error).toMatch(/HTTP 401.*still signed in/);
    expect(getConnection().token).toBe('tok');
  });

  it('403 is a refusal with the server reason', async () => {
    fetchMock.mockResolvedValue(json({ detail: 'the read scope is required' }, 403));
    const got = await settled();
    expect(got.result).toBeNull();
    expect(got.error).toBe('Refused by the server (HTTP 403): the read scope is required');
  });

  it.each([
    ['unknown dimension: colour', 'unknown dimension: colour'],
    [[{ loc: ['query', 'limit'], msg: 'too big' }], 'The server did not accept this query. Check its fields and values.'],
  ])('422 %j', async (detail, shown) => {
    fetchMock.mockResolvedValue(json({ detail }, 422));
    expect((await settled()).error).toBe(shown);
  });

  it.each([
    [500, () => json({ detail: 'indexing the capsule store failed' }, 500), 'indexing the capsule store failed'],
    [502, () => new Response('<html>', { status: 502, statusText: 'Bad Gateway' }), '502 Bad Gateway'],
    [503, () => json({ detail: 'not available' }, 503), 'not available'],
  ])('%i is reported', async (status, respond, reason) => {
    fetchMock.mockResolvedValue(respond());
    const got = await settled();
    expect(got.result).toBeNull();
    expect(got.error).toContain(reason);
    if (status !== 503) expect(got.error).toContain(`HTTP ${status}`);
  });
});

/** Every request stays open until the test answers it. */
function held() {
  const open: Array<{
    signal: AbortSignal;
    answer: (r: Response) => void;
    fail: (e: unknown) => void;
  }> = [];
  fetchMock.mockImplementation((_url, init) => new Promise((answerWith, fail) => {
    open.push({ signal: init!.signal!, answer: answerWith, fail });
  }));
  return open;
}

describe('abort and late answer', () => {
  it('aborts the fetch of a replaced filter and of a view that is left', () => {
    const open = held();
    const hook = view();
    hook.rerender({ filter: 'status:ok' });
    expect(open.map(r => r.signal.aborted)).toEqual([true, false]);
    hook.unmount();
    expect(open[1]!.signal.aborted).toBe(true);
  });

  it.each([
    ['answer', (r: ReturnType<typeof held>[number]) => r.answer(json(answer({ items: [run('OLD')] })))],
    ['abort error', (r: ReturnType<typeof held>[number]) => r.fail(new DOMException('aborted', 'AbortError'))],
  ])('a late %s does not replace the newer result', async (_name, finishLate) => {
    const open = held();
    const hook = view();
    hook.rerender({ filter: 'status:ok' });
    await act(async () => { open[1]!.answer(json(answer({ items: [run('NEW')] }))); });
    await waitFor(() => expect(hook.result.current.result?.items[0]?.run_id).toBe('NEW'));
    await act(async () => { finishLate(open[0]!); });
    expect(hook.result.current.result?.items[0]?.run_id).toBe('NEW');
    expect(hook.result.current.error).toBeNull();
    expect(hook.result.current.loading).toBe(false);
  });
});

describe('partial result', () => {
  const read = async (over: Record<string, unknown>) => {
    fetchMock.mockResolvedValue(json(answer(over)));
    return api.filterRuns({ f: 'status:error' });
  };

  it('keeps the server counts and reasons', async () => {
    const got = await read({ complete: false, truncated: true, matched: 40, incomplete_reasons: ['one unread'] });
    expect(got).toMatchObject({ complete: false, truncated: true, matched: 40, incomplete_reasons: ['one unread'] });
  });

  it('says so when the server gives no reason', async () => {
    const result = await read({ complete: false });
    render(<FilterBar value="status:error" onApply={() => {}} scope="node" onScopeChange={() => {}}
      result={result} loading={false} error={null} />);
    expect(screen.getByRole('note')).toHaveTextContent('the server gave no reason');
  });

  it.each([
    ['truncation', { truncated: true }],
    ['unusable capsules', { unusable_capsules: { total: 1, capsule_ids: ['x'] } }],
  ])('adds no reason when %s already explains it', async (_name, over) => {
    expect((await read({ complete: false, ...over })).incomplete_reasons).toEqual([]);
  });

  it('leaves out runs the list cannot show, and says how many', async () => {
    const bad = [
      null,
      'run',
      { ...run('B'), run_id: null },
      { ...run('C'), command: 'python x.py' },
      { ...run('D'), command: [1] },
      { ...run('E'), created_at: 5 },
    ];
    const got = await read({ matched: 7, items: [run('A'), ...bad] });
    expect(got.items.map(i => i.run_id)).toEqual(['A']);
    expect(got.matched).toBe(7);
    expect(got.complete).toBe(false);
    expect(got.incomplete_reasons).toEqual(['6 run(s) in the answer could not be read and are not listed']);
  });
});
