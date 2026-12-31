/**
 * A long run is read in parts (ADR-0339): the first part at once, the rest up to
 * a bound by itself, and past it on request. What is not loaded is said, and
 * nothing is concluded from it. The manifest's call counts are compared with the
 * whole run, not with the part at hand, and a difference is never a failed run.
 */
import { act, configure, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { FullCapsule } from '@/lib/api';

// Drawing 1,000 to 50,000 records takes seconds in jsdom on a busy machine: the
// default limits (1 s per wait, 5 s per test) measure the machine, not the code.
configure({ asyncUtilTimeout: 20_000 });
vi.setConfig({ testTimeout: 60_000 });

const TOTAL = 12_500;
const call = (i: number) => ({
  tool_call_id: `T${i}`, tool_name: `tool_${i}`, status: i === 12_400 ? 'error' : 'success',
  started_at: new Date(Date.UTC(2026, 0, 1) + i * 1000).toISOString(), duration_ms: 1,
});
type Page = { limit: number; offset: number };
const part = (total: number, { limit, offset }: Page): FullCapsule => ({
  run_id: 'LONG', capsule_path: '/c/LONG', manifest: { run_id: 'LONG', status: 'failure', tool_call_count: total },
  trace: [], model_calls: [], transport_model_calls: [],
  tool_calls: Array.from({ length: Math.max(0, Math.min(limit, total - offset)) }, (_, i) => call(offset + i)),
  lineage: [], assets: [], inputs: [], outputs: [],
  page: { offset, limit, totals: { trace: 0, model_calls: 0, transport_model_calls: 0, tool_calls: total, lineage: 0, assets: 0 } },
});
const getRun = vi.fn(async (_id: string, page: Page): Promise<FullCapsule> => part(TOTAL, page));
vi.mock('@/lib/api', () => ({ api: { getRun: (id: string, page: Page) => getRun(id, page) } }));

import EvidenceNotice from '@/components/dashboard/tabs/runs/EvidenceNotice';
import EventInspector from '@/components/dashboard/tabs/runs/EventInspector';
import UnloadedRecords from '@/components/dashboard/tabs/runs/UnloadedRecords';
import { RunFailureBanner } from '@/components/dashboard/tabs/runs/FailurePanels';
import { useRunDetail, type RunReading } from '@/components/dashboard/tabs/runs/useRunDetail';
import { SEEK_RECORDS, addPart, unloadedCalls } from '@/components/dashboard/tabs/runs/runPages';
import { callCountDifferences, runFailure } from '@/components/dashboard/tabs/runs/eventModel';

function Detail({ runId, event = '', reading }: { runId: string | null; event?: string; reading?: RunReading }) {
  const { capsule, error, rest } = useRunDetail(runId, reading);
  if (error) return <p role="alert">{error}</p>;
  if (!capsule) return <p>loading</p>;
  return (
    <>
      <p data-testid="held">{capsule.tool_calls.length}</p>
      <UnloadedRecords capsule={capsule} rest={rest} />
      <EvidenceNotice capsule={capsule} />
      <RunFailureBanner run={null as never} capsule={capsule} />
      <EventInspector capsule={capsule} selectedKey={event} onSelectKey={() => {}} />
    </>
  );
}
const held = () => screen.getByTestId('held').textContent;

beforeEach(() => {
  getRun.mockReset();
  getRun.mockImplementation(async (_id, page) => part(TOTAL, page));
});

describe('reading a long run in parts', () => {
  it('shows the first part, reads on up to the bound, then asks', async () => {
    let rest: (c: FullCapsule) => void = () => {};
    getRun.mockImplementation((_id, page) => (page.offset === 1_000
      ? new Promise(done => { rest = done; })
      : Promise.resolve(part(TOTAL, page))));
    render(<Detail runId="LONG" event="tool:T12400" />);
    await waitFor(() => expect(held()).toBe('1000'));
    // The next part is asked for just after the first one is drawn.
    await waitFor(() => expect(getRun).toHaveBeenCalledTimes(2));
    const loading = screen.getByRole('button', { name: 'Loading more records…' });
    fireEvent.click(loading); // already on its way: no second request
    expect(getRun).toHaveBeenCalledTimes(2);
    await act(async () => rest(part(TOTAL, { limit: 9_000, offset: 1_000 })));
    expect(held()).toBe('10000');

    // The failed call is in the part not loaded: nothing says that no call failed for certain.
    expect(screen.getByTestId('records-not-loaded')).toHaveTextContent('10,000 of 12,500 tool calls');
    expect(screen.getByTestId('run-failure-banner')).toHaveTextContent('2500 call records are not loaded yet, so a failed call may be missing');
    expect(screen.getByTestId('event-no-failure')).toHaveTextContent('2500 call records are not loaded yet');
    expect(screen.getByTestId('event-missing')).toHaveTextContent('not among the records loaded so far. It may be in the part that is not loaded yet.');
    expect(screen.getByTestId('event-counts')).toHaveTextContent('12,500 events, of which loaded: 10000 events');

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Load 2,500 more records of each' })); });
    expect(getRun.mock.calls.map(c => c[1])).toEqual([
      { limit: 1_000, offset: 0 }, { limit: 9_000, offset: 1_000 }, { limit: 10_000, offset: 10_000 },
    ]);
    expect(held()).toBe('12500');
    expect(screen.queryByTestId('records-not-loaded')).toBeNull();
    expect(screen.queryByTestId('event-missing')).toBeNull();
    expect(screen.getByTestId('run-failure-banner')).toHaveTextContent('First observed failing event: tool call tool_12400');
    expect(screen.queryByTestId('evidence-counts')).toBeNull();
  });

  it('holds no more than the maximum of each list, and then offers no more', async () => {
    getRun.mockImplementation(async (_id, page) => part(120_000, page));
    render(<Detail runId="LONG" />);
    await waitFor(() => expect(held()).toBe('10000'));
    for (const upTo of [20_000, 30_000, 40_000, 50_000]) {
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Load 10,000 more records of each' })); });
      expect(held()).toBe(String(upTo));
    }
    expect(screen.queryByRole('button', { name: /more records/ })).toBeNull();
    expect(screen.getByTestId('records-not-loaded')).toHaveTextContent(
      'This view holds no more than 50,000 records of each list. The rest is in the run’s files: /c/LONG',
    );
    expect(getRun.mock.calls.every(([, p]) => p.offset + p.limit <= 50_000)).toBe(true);
  });

  it('asks once for a short run, and takes an answer without page as the whole run', async () => {
    getRun.mockImplementation(async (_id, page) => part(3, page));
    const { unmount } = render(<Detail runId="LONG" />);
    await waitFor(() => expect(held()).toBe('3'));
    expect(getRun).toHaveBeenCalledTimes(1);
    unmount();

    getRun.mockClear();
    getRun.mockImplementation(async () => ({ ...part(1_500, { limit: 1_500, offset: 0 }), page: undefined }));
    render(<Detail runId="LONG" />);
    await waitFor(() => expect(held()).toBe('1500'));
    expect(getRun).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('records-not-loaded')).toBeNull();
  });

  it('keeps what was read when a part fails, and tries again on request', async () => {
    let fail = true;
    getRun.mockImplementation(async (_id, page) => {
      if (page.offset > 0 && fail) throw new Error('connection lost');
      return part(1_500, page);
    });
    render(<Detail runId="LONG" />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load more records of this runconnection lost');
    expect(held()).toBe('1000');
    fail = false;
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /^Load 500 more/ })); });
    expect(held()).toBe('1500');
  });

  it.each([
    ['a shorter run', async (_id: string, page: Page) => part(page.offset > 0 ? 1_200 : 1_500, page)],
    ['a 409', async (_id: string, page: Page) => {
      if (page.offset > 0) throw Object.assign(new Error('retry'), { status: 409 });
      return part(1_500, page);
    }],
  ])('never joins parts of two states of the run: %s', async (_name, answer) => {
    getRun.mockImplementation(answer);
    render(<Detail runId="LONG" />);
    expect(await screen.findByText(/The run changed while it was read/)).toBeTruthy();
    expect(held()).toBe('1000');
    getRun.mockImplementation(async (_id, page) => part(1_200, page));
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Read the run again' })); });
    await waitFor(() => expect(held()).toBe('1200'));
  });

  it('drops a part that arrives after another run was opened', async () => {
    let late: (c: FullCapsule) => void = () => {};
    getRun.mockImplementation((id, page) => {
      if (id === 'NEXT') return Promise.resolve({ ...part(2, page), run_id: 'NEXT' });
      return page.offset > 0 ? new Promise(done => { late = done; }) : Promise.resolve(part(1_500, page));
    });
    const { rerender } = render(<Detail runId="LONG" />);
    await waitFor(() => expect(held()).toBe('1000'));
    rerender(<Detail runId="NEXT" />);
    await waitFor(() => expect(held()).toBe('2'));
    await act(async () => late(part(1_500, { limit: 9_000, offset: 1_000 })));
    expect(held()).toBe('2');
  });

  const asked = () => getRun.mock.calls.map(c => c[1]);

  it('holds at the first part for the Trace view, and reads on when it is left', async () => {
    const { rerender } = render(<Detail runId="LONG" reading={{ hold: true }} />);
    const more = await screen.findByRole('button', { name: 'Load 2,000 more records of each' });
    expect(held()).toBe('1000');
    await act(async () => { fireEvent.click(more); });
    expect(held()).toBe('3000');
    expect(asked()).toEqual([{ limit: 1_000, offset: 0 }, { limit: 2_000, offset: 1_000 }]);
    rerender(<Detail runId="LONG" reading={{ hold: false }} />);
    await waitFor(() => expect(held()).toBe('10000'));
    expect(asked().at(-1)).toEqual({ limit: 7_000, offset: 3_000 });
  });

  it('reads on for a linked event, never calls it missing meanwhile, and stops once it is there', async () => {
    getRun.mockImplementation(async (_id, page) => part(40_000, page));
    render(<Detail runId="LONG" event="tool:T12400" reading={{ hold: true, seek: 'tool:T12400' }} />);
    expect(await screen.findByText(/reading on to find it/)).toBeTruthy();
    await waitFor(() => expect(held()).toBe('20000'));
    expect(screen.queryByText(/reading on to find it/)).toBeNull();
    expect(screen.queryByTestId('event-missing')).toBeNull();
    expect(asked()).toHaveLength(3);
  });

  it('stops looking at the bound, and at once for a stream that is whole', async () => {
    getRun.mockImplementation(async (_id, page) => part(60_000, page));
    const { unmount } = render(<Detail runId="LONG" event="tool:GONE" reading={{ hold: true, seek: 'tool:GONE' }} />);
    await waitFor(() => expect(held()).toBe(String(SEEK_RECORDS)));
    expect(await screen.findByTestId('event-missing')).toHaveTextContent('not among the records loaded so far');
    expect(asked()).toHaveLength(6);
    unmount();

    getRun.mockClear();
    render(<Detail runId="LONG" reading={{ hold: true, seek: 'model:GONE' }} />);
    await waitFor(() => expect(held()).toBe('1000'));
    expect(asked()).toHaveLength(1);
  });

  it('does not ask again by itself after a part failed', async () => {
    getRun.mockImplementation(async (_id, page) => {
      if (page.offset > 0) throw new Error('connection lost');
      return part(TOTAL, page);
    });
    render(<Detail runId="LONG" reading={{ hold: true, seek: 'tool:T12400' }} />);
    expect(await screen.findByText('Could not load more records of this run')).toBeTruthy();
    expect(asked()).toHaveLength(2);
  });

  it('joins only the part that follows', () => {
    const first = part(30, { limit: 10, offset: 0 });
    expect(addPart(first, part(30, { limit: 10, offset: 20 }))).toBeNull();
    const more = addPart(first, part(31, { limit: 10, offset: 10 }))!;
    expect([more.tool_calls.length, unloadedCalls(more)]).toEqual([20, 11]);
  });
});

describe('call counts of the manifest', () => {
  const capsule = (manifest: Record<string, unknown>, over: Partial<FullCapsule> = {}): FullCapsule => ({
    ...part(2, { limit: 5, offset: 0 }), page: undefined, model_calls: [{ model_call_id: 'M1' }],
    manifest: { status: 'success', exit_code: 0, ...manifest }, ...over,
  });

  it('gives both numbers and does not call it a failure', () => {
    const c = capsule({ model_call_count: 5, tool_call_count: 1 }, { unparsed_lines: { 'model-calls.jsonl': 4 } });
    render(<EvidenceNotice capsule={c} />);
    const note = screen.getByRole('note', { name: 'Call counts differ' });
    expect(note).toHaveTextContent('The manifest declares 5 model calls; 1 was read from model-calls.jsonl (4 lines of it could not be read).');
    expect(note).toHaveTextContent('The manifest declares 1 tool call; 2 were read from tool-calls.jsonl.');
    expect(note).toHaveTextContent('This does not say that the run failed.');
    expect(screen.queryByRole('alert')).toBeNull();
    expect(runFailure(null, c.manifest)).toBeNull();
  });

  it.each([
    ['equal counts', capsule({ model_call_count: 1, tool_call_count: 2 })],
    ['no count declared', capsule({ model_call_count: null })],
    ['a count that included HTTP attempts', capsule({ model_call_count: 3 }, { transport_model_calls: [{}, {}] })],
    ['files that are not on disk', capsule({ model_call_count: 7 }, { capsule_available: false })],
    ['a part of a run whose totals agree', { ...part(TOTAL, { limit: 10, offset: 0 }) }],
  ])('says nothing for %s', (_name, c) => {
    expect(callCountDifferences(c)).toEqual([]);
  });
});
