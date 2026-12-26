/**
 * Runs → Sessions: what `nova session list` and `nova session show` print, the turns of one
 * session in order with the first failure marked, and every other `nova session` command as a
 * line to copy, with the reason. A turn that could not be read is never counted as passed.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { CapabilityState } from '@/lib/featureGate';

const capability = vi.hoisted(() => ({ state: { state: 'available' } as unknown }));
const consoleRead = vi.hoisted(() => vi.fn());

vi.mock('@/lib/featureGate', async (orig) => ({
  ...(await orig<typeof import('@/lib/featureGate')>()),
  useCapabilityState: () => capability.state as CapabilityState,
}));
vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return { ...real, api: { ...real.api, consoleRead } };
});

import SessionsView from '@/components/dashboard/tabs/runs/SessionsView';
import { COMMANDS } from '@/components/dashboard/commands/commandRegistry';
import { createCommandIndex } from '@/components/dashboard/commands/paletteIndex';
import { navPaletteCommands } from '@/components/dashboard/paletteCommands';
import { copyOnlyCommands, firstFailure, readSession, readSessionList } from '@/lib/sessionView';
import { NAV_GROUPS } from '@/lib/tabRegistry';
import { ServeApiError } from '@/lib/api';

const SID = '01JSESSIONAAAAAAAAAAAAAAAA';
const digest = `sha256:${'a'.repeat(64)}`;

type Over = Record<string, unknown>;
const turn = (sequence: number, runId: string, over: Over = {}) => ({
  member: { run_id: runId, capsule_ref: digest, sequence, started_at: '2026-12-25T10:00:00Z' },
  status: 'ok', run_status: 'success', duration_ms: 2000, ...over,
});
const FAILED = { run_status: 'failure', duration_ms: 400 };

function show(members: ReturnType<typeof turn>[], stats: Over = {}) {
  return {
    session: {
      schema_version: '0.1.0', session_id: SID, session_kind: 'conversation',
      created_at: '2026-12-25T09:00:00Z', user_ref: 'user-7f',
      member_runs: members.map((m) => m.member),
    },
    members,
    stats: {
      turns: members.length, total_duration_ms: 4400, duration_reported_members: members.length,
      tokens_reported_members: 0, cost_reported_members: 0, ...stats,
    },
  };
}
const THREE = [turn(0, 'run-a'), turn(1, 'run-b', FAILED), turn(2, 'run-c', FAILED)];
const LIST = [{
  session_id: SID, session_kind: 'conversation', created_at: '2026-12-25T09:00:00Z',
  member_runs: THREE.map((m) => m.member),
}];

const answer = (result: unknown, extra: Over = {}) => ({ operation: 'x', result, truncated: false, warnings: [], ...extra });
function serve(list: unknown, detail: unknown = show(THREE), extra: Over = {}) {
  consoleRead.mockImplementation(async (slug: string) => (
    slug === 'session-list' ? answer(list, extra) : answer(detail, extra)
  ));
}
const at = (query: string) => window.history.replaceState({}, '', `/dashboard?tab=runs&sub=sessions${query}`);
const param = (key: string) => new URLSearchParams(window.location.search).get(key);
const view = () => render(<SessionsView refreshTick={0} onShowRuns={() => {}} />);
const turns = () => within(screen.getByRole('list', { name: 'Turns, in order' })).getAllByRole('listitem');
const openFirst = () => screen.queryByRole('button', { name: 'Open first failure' });

beforeEach(() => {
  capability.state = { state: 'available' };
  consoleRead.mockReset();
  serve(LIST);
  at('');
});
afterEach(cleanup);

describe('the answers of the two read commands', () => {
  it('reads the list and refuses an answer of another shape', () => {
    expect(readSessionList(LIST)).toEqual([
      { sessionId: SID, kind: 'conversation', turns: 3, createdAt: '2026-12-25T09:00:00Z', finalizedAt: null },
    ]);
    expect(readSessionList({ sessions: [] })).toBeNull();
    expect(readSession([])).toBeNull();
  });

  it('puts the turns in their recorded order and finds the first that failed', () => {
    const session = readSession(show([THREE[2]!, THREE[0]!, THREE[1]!]))!;
    expect(session.turns.map((t) => t.runId)).toEqual(['run-a', 'run-b', 'run-c']);
    expect(firstFailure(session.turns)).toEqual({ failure: session.turns[1], unreadBefore: 0 });
  });

  it.each(['failure', 'error', 'aborted'])('counts a run recorded as %s as failed', (status) => {
    const session = readSession(show([turn(0, 'run-a', { run_status: status })]))!;
    expect(firstFailure(session.turns).failure?.runId).toBe('run-a');
  });

  it('counts a turn that could not be read before the failure, and never as a failure', () => {
    const session = readSession(show([
      turn(0, 'run-a', { status: 'missing', run_status: undefined }),
      turn(1, 'run-b', { status: 'tampered', run_status: undefined }),
      turn(2, 'run-c', { run_status: undefined }),
      turn(3, 'run-d', FAILED),
      turn(4, 'run-e', { status: 'missing', run_status: undefined }),
    ]))!;
    expect(session.turns.map((t) => t.state)).toEqual(['missing', 'changed', 'unrecorded', 'failed', 'missing']);
    expect(firstFailure(session.turns)).toEqual({ failure: session.turns[3], unreadBefore: 3 });
  });

  it('marks a total that not every turn recorded as a lower bound, and an absent one as absent', () => {
    const session = readSession(show(THREE, {
      total_duration_ms: 4400, duration_reported_members: 2, total_tokens: 90, tokens_reported_members: 3,
      calls_without_total_tokens: 1, cost_by_currency: undefined,
    }))!;
    expect(session.duration).toBe('at least 4.4s');
    expect(session.tokens).toBe('at least 90');
    expect(session.cost).toBe('not recorded');
  });
});

describe('the list', () => {
  it('asks the server once, as `nova session list` does, and shows each session', async () => {
    view();
    const row = await screen.findByRole('button', { name: new RegExp(SID) });
    expect(row.textContent).toContain('conversation');
    expect(row.textContent).toContain('3 turns');
    expect(consoleRead.mock.calls.map((c) => [c[0], c[1]])).toEqual([['session-list', {}]]);
  });

  it('says what to do when there is no session', async () => {
    serve([]);
    view();
    expect(await screen.findByText('No sessions yet.')).toBeTruthy();
    expect(screen.getAllByText(/nova session new/).length).toBeGreaterThan(0);
  });

  it('does not call a list empty when the server could not read a session', async () => {
    serve([], undefined, { warnings: ['1 session cannot be read'] });
    view();
    expect(await screen.findByText('1 session cannot be read')).toBeTruthy();
    expect(screen.queryByText('No sessions yet.')).toBeNull();
  });

  it('says that the list is cut', async () => {
    serve(LIST, undefined, { truncated: true });
    view();
    expect(await screen.findByText('The first 1 sessions.')).toBeTruthy();
  });

  it('shows a refused read as refused, not as an empty list', async () => {
    consoleRead.mockRejectedValue(new ServeApiError(403, 'this token lacks the read scope'));
    view();
    expect((await screen.findByRole('alert')).textContent).toContain('Refused: the session list');
    expect(screen.queryByText('No sessions yet.')).toBeNull();
  });

  it('says that an answer of another shape cannot be read', async () => {
    serve({ surprise: true });
    view();
    expect((await screen.findByRole('alert')).textContent).toContain('Could not load the session list');
  });

  it('sends no read to a server that does not serve them, and says how to turn them on', () => {
    capability.state = { state: 'not-enabled', flag: null };
    view();
    const note = screen.getByTestId('feature-unavailable');
    expect(note.textContent).toContain('nova serve --experimental --console-read');
    expect(note.textContent).toContain('nova session list');
    expect(consoleRead).not.toHaveBeenCalled();
  });
});

describe('one session', () => {
  it('opens from the list, moves focus to it and reads `nova session show`', async () => {
    view();
    fireEvent.click(await screen.findByRole('button', { name: new RegExp(SID) }));
    await screen.findByRole('list', { name: 'Turns, in order' });
    expect(param('session')).toBe(SID);
    expect(consoleRead).toHaveBeenCalledWith('session-show', { session_id: SID }, expect.anything());
    expect(document.activeElement?.textContent).toContain(SID);
  });

  it('shows the turns in order, the first failure marked, and the totals', async () => {
    at(`&session=${SID}`);
    view();
    await screen.findByRole('list', { name: 'Turns, in order' });
    expect(turns().map((li) => /run-[abc]/.exec(li.textContent ?? '')?.[0])).toEqual(['run-a', 'run-b', 'run-c']);
    expect(turns()[1]!.textContent).toContain('First failure');
    expect(turns()[2]!.textContent).not.toContain('First failure');
    const headline = screen.getByTestId('session-summary').textContent;
    expect(headline).toContain('3 turns');
    expect(headline).toContain('2 failed');
    expect(headline).toContain('4.4s');
    expect(screen.getByText('nova session show ' + SID)).toBeTruthy();
  });

  it('opens the first failure in the run view, and Back leads to the same turn', async () => {
    at(`&session=${SID}`);
    view();
    await screen.findByRole('list', { name: 'Turns, in order' });
    const entries = window.history.length;
    fireEvent.click(openFirst()!);
    expect(param('run')).toBe('run-b');
    expect(param('sub')).toBeNull();
    expect(param('session')).toBeNull();
    expect(window.history.length).toBe(entries + 1);
    window.history.back();
    await waitFor(() => expect(param('sub')).toBe('sessions'));
    expect(param('session')).toBe(SID);
    expect(param('turn')).toBe('1');
  });

  it('puts the focus back on the turn the address names', async () => {
    at(`&session=${SID}&turn=2`);
    view();
    const button = await screen.findByRole('button', { name: 'Open run, turn 2' });
    await waitFor(() => expect(document.activeElement).toBe(button));
    expect(turns()[2]!.getAttribute('aria-current')).toBe('true');
  });

  it('offers no run to open for a turn the server did not read, and does not call it absent', async () => {
    serve(LIST, show([
      turn(0, 'run-a', { status: 'missing', run_status: undefined }),
      turn(1, 'run-b', { status: 'tampered', run_status: undefined }),
      turn(2, 'run-c', FAILED),
    ]));
    at(`&session=${SID}`);
    view();
    await screen.findByRole('list', { name: 'Turns, in order' });
    expect(turns()[0]!.textContent).toContain('not read by this server');
    expect(turns()[0]!.textContent).not.toContain('not found');
    expect(turns()[0]!.textContent).not.toContain('recorded');
    expect(within(turns()[0]!).queryByRole('button')).toBeNull();
    expect(turns()[1]!.textContent).toContain('changed since it was added');
    expect(screen.getByText(/2 earlier turns could not be read/)).toBeTruthy();
  });

  it('says that the server did not look where the session records the capsule', async () => {
    const far = turn(0, 'run-a', { status: 'missing', run_status: undefined });
    serve(LIST, show([{ ...far, member: { ...far.member, capsule_ref: `../elsewhere@${digest}` } }]));
    at(`&session=${SID}`);
    view();
    await screen.findByRole('list', { name: 'Turns, in order' });
    expect(turns()[0]!.textContent).toContain('not read by this server');
    expect(turns()[0]!.textContent).toContain('does not follow the recorded location');
  });

  it('offers no run for a copy in the session folder, and says where it is', async () => {
    const capsuleDir = `~/.novafabric/sessions/${SID}/capsules/run-b`;
    serve(LIST, show([
      turn(0, 'run-a'),
      turn(1, 'run-b', { ...FAILED, from_session_folder: true, capsule_dir: capsuleDir }),
      turn(2, 'run-c', FAILED),
    ]));
    at(`&session=${SID}`);
    view();
    await screen.findByRole('list', { name: 'Turns, in order' });
    expect(within(turns()[1]!).queryByRole('button')).toBeNull();
    expect(turns()[1]!.textContent).toContain(capsuleDir);
    expect(turns()[1]!.textContent).toContain('the run view does not open it');
    // The first failure stays the first: the button must not jump to the next one.
    expect(turns()[1]!.textContent).toContain('First failure');
    expect(openFirst()).toBeNull();
    expect(screen.getByText(/The first failure is turn 1/)).toBeTruthy();
  });

  it('does not read a cut list with unread turns as no failure', async () => {
    serve(LIST, show([
      turn(0, 'run-a'), turn(1, 'run-b', { status: 'missing', run_status: undefined }),
    ], { turns: 900 }), { truncated: true });
    at(`&session=${SID}`);
    view();
    expect(await screen.findByText(
      'The turns shown that could be read record no failure. 1 of those shown could not be read.',
    )).toBeTruthy();
  });

  it('keeps the focus when the browser goes Back to the list, and forward again', async () => {
    view();
    fireEvent.click(await screen.findByRole('button', { name: new RegExp(SID) }));
    await screen.findByRole('list', { name: 'Turns, in order' });
    window.history.back();
    await waitFor(() => expect(param('session')).toBeNull());
    await waitFor(() => expect(document.activeElement?.getAttribute('data-session-id')).toBe(SID));
  });

  const total = (name: string) => screen.getByText(name).nextElementSibling!.textContent;

  it('does not call a total unrecorded when turns were not read', async () => {
    serve(LIST, show([
      turn(0, 'run-a', { status: 'missing', run_status: undefined }),
      turn(1, 'run-b', { status: 'tampered', run_status: undefined }),
    ], { missing: 1, tampered: 1, duration_reported_members: 0 }));
    at(`&session=${SID}`);
    view();
    await screen.findByRole('list', { name: 'Turns, in order' });
    expect(total('Total tokens')).toBe('unknown: 2 turns not read');
    expect(total('Recorded cost')).toBe('unknown: 2 turns not read');
  });

  it('says that a cost that could not be read is unknown, not unrecorded', async () => {
    serve(LIST, show([turn(0, 'run-a')], { cost_unreadable_members: 1 }));
    at(`&session=${SID}`);
    view();
    await screen.findByRole('list', { name: 'Turns, in order' });
    expect(total('Recorded cost')).toBe('unknown: the cost of 1 turn could not be read');
    expect(total('Total tokens')).toBe('not recorded');
  });

  it('claims no failure only for the turns it read', async () => {
    serve(LIST, show([turn(0, 'run-a'), turn(1, 'run-b', { status: 'missing', run_status: undefined })]));
    at(`&session=${SID}`);
    view();
    expect(await screen.findByText(/The turns that could be read record no failure/)).toBeTruthy();
    expect(openFirst()).toBeNull();
  });

  it('says that no turn recorded a failure', async () => {
    serve(LIST, show([turn(0, 'run-a')]));
    at(`&session=${SID}`);
    view();
    expect(await screen.findByText('None of the turns recorded a failure.')).toBeTruthy();
    expect(openFirst()).toBeNull();
  });

  it('says which turns are shown when the server cut them, and repeats its warnings', async () => {
    serve(LIST, show([turn(0, 'run-a')], { turns: 900 }), {
      truncated: true, warnings: ['a recorded capsule location is not followed here; `nova session show` reads it'],
    });
    at(`&session=${SID}`);
    view();
    expect(await screen.findByText('The first 1 of 900 turns.')).toBeTruthy();
    const detail = within(screen.getByRole('region', { name: 'Session' }));
    expect(detail.getByText(/a recorded capsule location is not followed here/)).toBeTruthy();
    expect(detail.getByText('The turns shown record no failure.')).toBeTruthy();
  });

  it('says that a session without turns has none', async () => {
    serve(LIST, show([]));
    at(`&session=${SID}`);
    view();
    expect(await screen.findByText('This session has no turns yet.')).toBeTruthy();
  });

  it('says that the session could not be read', async () => {
    consoleRead.mockImplementation(async (slug: string) => {
      if (slug === 'session-list') return answer(LIST);
      throw new ServeApiError(404, 'there is no session with this id');
    });
    at('&session=nope');
    view();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('there is no session with this id');
  });
});

describe('the commands that stay copy only', () => {
  it('lists each with a reason, as a line the CLI takes', () => {
    const rows = copyOnlyCommands(SID);
    expect(rows.map((r) => r.command).sort()).toEqual(
      ['add', 'export', 'import', 'new', 'reindex', 'replay', 'verify-bundle'].map((n) => `nova session ${n}`),
    );
    for (const row of rows) {
      const def = COMMANDS.find((c) => c.name === row.command)!;
      expect(row.line.startsWith(row.command), row.line).toBe(true);
      for (const flag of row.line.match(/--[a-z-]+/g) ?? []) {
        expect(def.fields.map((f) => f.key), row.line).toContain(flag.slice(2));
      }
      expect(row.why.length, row.command).toBeGreaterThan(20);
    }
    expect(rows.find((r) => r.command === 'nova session export')!.line).toContain(SID);
    expect(copyOnlyCommands(null).find((r) => r.command === 'nova session add')!.line).toContain('<session_id>');
  });

  it('is on the screen with the command and the reason', async () => {
    view();
    const summary = await screen.findByText('Copy only commands (7)');
    const box = summary.closest('details')!;
    for (const row of copyOnlyCommands(null)) {
      expect(box.textContent).toContain(row.line);
      expect(box.textContent).toContain(row.why);
    }
  });
});

describe('the command palette', () => {
  it('has an entry that opens the sessions', () => {
    window.history.replaceState({}, '', '/dashboard?tab=runs');
    const open = vi.fn();
    const entry = navPaletteCommands(NAV_GROUPS, open).find((c) => c.id === 'runs:sessions')!;
    expect(entry.label).toBe('Runs › Sessions');
    entry.run();
    expect(open).toHaveBeenCalledWith('runs');
    expect(param('sub')).toBe('sessions');
  });

  it('puts the keyboard in the view, not before the sidebar', () => {
    window.history.replaceState({}, '', '/dashboard?tab=home');
    const main = document.body.appendChild(Object.assign(document.createElement('main'), { id: 'main-content', tabIndex: -1 }));
    navPaletteCommands(NAV_GROUPS, vi.fn()).find((c) => c.id === 'runs:sessions')!.run();
    expect(document.activeElement).toBe(main);
    main.remove();
  });

  it.each(['nova session list', 'nova session show'])('%s opens the sessions', (command) => {
    window.history.replaceState({}, '', '/dashboard?tab=home');
    const open = vi.fn();
    const hit = createCommandIndex(open, vi.fn())(command).items.find((c) => c.label === command)!;
    hit.run();
    expect(open).toHaveBeenCalledWith('runs');
    expect(param('sub')).toBe('sessions');
  });
});
