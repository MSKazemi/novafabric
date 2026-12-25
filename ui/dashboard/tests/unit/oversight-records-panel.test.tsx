/**
 * Human-oversight records (`nova hitl thread show` / `override list` / `rationale show`)
 * read from the run record the server already returns.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import OversightRecordsPanel from '@/components/dashboard/tabs/governance/OversightRecordsPanel';
import { ROW_LIMIT, readOversightRecords } from '@/lib/oversightRecords';
import { HIDDEN_ADDRESS, HIDDEN_SECRET } from '@/lib/shownText';

const mock = vi.hoisted(() => ({ getRunManifest: vi.fn() }));
vi.mock('@/lib/api', () => ({
  api: mock,
  ServeApiError: class ServeApiError extends Error {
    constructor(public status: number, message: string) { super(message); }
  },
}));

const D = (c: string) => `sha256:${c.repeat(64)}`;

const turn = (id: string, over: Record<string, unknown> = {}) => ({
  turn_id: id, author: 'human:fp:0123456789abcdef', role: 'human',
  content_digest: D('a'), at: '2026-12-01T10:00:00Z', ...over,
});

const override = (ref: string, over: Record<string, unknown> = {}) => ({
  turn_ref: ref, overridden_action_digest: D('b'), override_action_digest: D('c'),
  overrider: 'human:fp:0123456789abcdef', reason: 'risk_too_high',
  at: '2026-12-01T10:01:00Z', ...over,
});

const run = (conversation?: unknown, extra: Record<string, unknown> = {}) => ({
  run_id: 'R1',
  manifest: conversation === undefined ? {} : { facets: { conversation } },
  ...extra,
});

function read(id = 'R1') {
  render(<OversightRecordsPanel runIds={[]} />);
  fireEvent.change(screen.getByLabelText('Run ID'), { target: { value: id } });
  fireEvent.click(screen.getByRole('button', { name: 'Read records' }));
}

beforeEach(() => { mock.getRunManifest.mockReset(); });

describe('OversightRecordsPanel', () => {
  it('asks for a run id and reads nothing until told to', () => {
    render(<OversightRecordsPanel runIds={[]} />);
    expect(screen.getByRole('button', { name: 'Read records' })).toBeDisabled();
    expect(mock.getRunManifest).not.toHaveBeenCalled();
  });

  it('says a run has no conversation facet', async () => {
    mock.getRunManifest.mockResolvedValue(run());
    read();
    expect(await screen.findByText(/No conversation facet in this run/)).toBeInTheDocument();
  });

  it('shows a refused read as an error, never as no records', async () => {
    mock.getRunManifest.mockRejectedValue(new Error('404 run not found'));
    read();
    expect(await screen.findByRole('alert')).toHaveTextContent('404 run not found');
    expect(screen.queryByText(/No conversation facet/)).not.toBeInTheDocument();
  });

  it('shows a run whose capsule is not on disk as unreadable', async () => {
    mock.getRunManifest.mockResolvedValue(run(undefined, { capsule_available: false }));
    read();
    expect(await screen.findByRole('alert')).toHaveTextContent(/capsule is not on disk/);
    expect(screen.queryByText(/No conversation facet/)).not.toBeInTheDocument();
  });

  it('lists turns, overrides and rationales, and flags what does not resolve', async () => {
    mock.getRunManifest.mockResolvedValue(run({
      turns: [turn('t1'), turn('t2', { parent_turn_id: 'gone' })],
      override: [override('t1'), override('t9')],
      rationale: [{ turn_ref: 't2', stated_reason_digest: D('d'), surfaced_at: '2026-12-01T10:02:00Z', model_ref: 'm-1' }],
    }, { findings: [{ code: 'seal_invalid', message: 'capsule R1: seal verification failed' }] }));
    read();

    const thread = await screen.findByRole('table', { name: 'Conversation thread' });
    expect(within(thread).getByText('broken parent')).toBeInTheDocument();
    const overrides = screen.getByRole('table', { name: 'Overrides' });
    expect(within(overrides).getAllByRole('row')).toHaveLength(3);
    expect(within(overrides).getByText('dangling turn_ref')).toBeInTheDocument();
    expect(within(screen.getByRole('table', { name: 'Rationale' })).getByText('m-1')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('seal verification failed');
    expect(mock.getRunManifest).toHaveBeenCalledWith('R1');
  });

  it('reports a defective record by index without printing its content', async () => {
    mock.getRunManifest.mockResolvedValue(run({
      turns: [turn('t1')],
      override: [override('t1', { reason: 'Alice said the answer was wrong' })],
    }));
    read();
    expect(await screen.findByText(/entry 0: not a valid override record/)).toBeInTheDocument();
    expect(screen.queryByText(/Alice/)).not.toBeInTheDocument();
  });

  it('shows a malformed conversation facet as an error', async () => {
    mock.getRunManifest.mockResolvedValue(run({ turns: [{ turn_id: 't1' }] }));
    read();
    expect(await screen.findByRole('alert')).toHaveTextContent(/conversation facet is malformed/);
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('drops the records of one run when the run id changes', async () => {
    mock.getRunManifest.mockResolvedValue(run({ turns: [turn('t1')] }));
    read();
    await screen.findByRole('table', { name: 'Conversation thread' });
    fireEvent.change(screen.getByLabelText('Run ID'), { target: { value: 'R2' } });
    await waitFor(() => expect(screen.queryByRole('table')).not.toBeInTheDocument());
  });
});

describe('readOversightRecords', () => {
  const ok = (conversation: unknown) => {
    const view = readOversightRecords(run(conversation));
    if (view.kind !== 'ok') throw new Error(view.kind);
    return view;
  };

  it('treats a ref to a duplicated turn id as dangling', () => {
    const view = ok({ turns: [turn('t1'), turn('t1')], override: [override('t1')] });
    expect(view.duplicateTurnIds).toEqual(['t1']);
    expect(view.overrides.records[0].dangling).toBe(true);
  });

  it('counts a self parent as broken and an absent one as a root', () => {
    const view = ok({ turns: [turn('t1'), turn('t2', { parent_turn_id: 't2' })] });
    expect(view.turns.map((t) => t.brokenParent)).toEqual([false, true]);
  });

  it('rejects a no-op override and a list that is not a list', () => {
    const view = ok({
      turns: [turn('t1')],
      override: [override('t1', { override_action_digest: D('b') })],
      rationale: {},
    });
    expect(view.overrides.defects).toEqual(['entry 0: not a valid override record']);
    expect(view.rationales.defects).toEqual(['rationale is not a list']);
  });

  it('bounds the rows it returns and keeps the total', () => {
    const view = ok({ turns: Array.from({ length: ROW_LIMIT + 5 }, (_, i) => turn(`t${i}`)) });
    expect(view.turns).toHaveLength(ROW_LIMIT);
    expect(view.turnTotal).toBe(ROW_LIMIT + 5);
  });

  it('prints no address and no credential of a stored record', async () => {
    const mail = 'jane.doe@example.org';
    const wide = 'human:jane.doe\uff20example.org';
    mock.getRunManifest.mockResolvedValue(run({
      turns: [turn(mail, { author: wide }), turn(mail), turn('t2', { parent_turn_id: mail })],
      override: [override(mail, { overrider: wide })],
      rationale: [
        { turn_ref: mail, model_ref: 'https://jane:hunter2-long@models.example/m', surfaced_at: '2026-12-01T10:00:00Z', stated_reason_digest: D('d') },
        { turn_ref: 't2', model_ref: 'acme/assistant@v2', surfaced_at: '2026-12-01T10:00:00Z', stated_reason_digest: D('d') },
      ],
    }));
    read();
    expect(await screen.findByText('acme/assistant@v2')).toBeInTheDocument();
    expect(document.body).toHaveTextContent(HIDDEN_ADDRESS);
    expect(document.body).toHaveTextContent(HIDDEN_SECRET);
    for (const text of ['jane', 'example', 'hunter2']) expect(document.body.innerHTML).not.toContain(text);
  });
});
