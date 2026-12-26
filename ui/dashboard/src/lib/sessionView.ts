/**
 * What `nova session list --json` and `nova session show --json` answer, as the Sessions view
 * draws it, and the `nova session` commands the view does not run.
 *
 * A turn that could not be read (no capsule, a changed capsule, no recorded status) is never
 * counted as passed: "no failure" is said only of the turns that were read.
 */
import { formatDuration } from './chartFormat';
import { novaCommand, orPlaceholder, placeholder } from './shell';

export interface SessionSummary {
  sessionId: string;
  kind: string;
  turns: number;
  createdAt: string;
  finalizedAt: string | null;
}

export type TurnState = 'passed' | 'failed' | 'partial' | 'missing' | 'changed' | 'unrecorded';

export interface Turn {
  sequence: number;
  runId: string;
  role: string | null;
  state: TurnState;
  /** The state in words: the recorded status, or why there is none. */
  says: string;
  durationMs: number | null;
  /** Whether the run view opens the copy of the capsule that this turn was read from. */
  openable: boolean;
  /** Where the capsule is, or where the server did not look; null when there is nothing to add. */
  note: string | null;
}

export interface SessionDetail {
  kind: string;
  createdAt: string;
  finalizedAt: string | null;
  userRef: string | null;
  turns: Turn[];
  /** All turns of the session; more than `turns` when the server cut them. */
  totalTurns: number;
  duration: string;
  tokens: string;
  cost: string;
}

/** The statuses the run list counts as failed. */
const FAILED = new Set(['failure', 'error', 'aborted']);
/** The turns whose outcome is not known. */
const UNREAD = new Set<TurnState>(['missing', 'changed', 'unrecorded']);

type Record_ = Record<string, unknown>;
const isRecord = (v: unknown): v is Record_ => typeof v === 'object' && v !== null && !Array.isArray(v);
const text = (v: unknown): string | null => (typeof v === 'string' && v !== '' ? v : null);
const count = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) ? v : 0);

export function readSessionList(result: unknown): SessionSummary[] | null {
  if (!Array.isArray(result)) return null;
  const sessions: SessionSummary[] = [];
  for (const item of result) {
    if (!isRecord(item) || !text(item.session_id) || !Array.isArray(item.member_runs)) return null;
    sessions.push({
      sessionId: item.session_id as string,
      kind: text(item.session_kind) ?? 'kind not recorded',
      turns: item.member_runs.length,
      createdAt: text(item.created_at) ?? '',
      finalizedAt: text(item.finalized_at),
    });
  }
  return sessions;
}

function readTurn(item: unknown): Turn | null {
  if (!isRecord(item) || !isRecord(item.member)) return null;
  const { run_id: runId, sequence, role } = item.member;
  if (!text(runId) || typeof sequence !== 'number') return null;
  const recorded = text(item.run_status);
  const missing = item.status === 'missing';
  const inSessionFolder = item.from_session_folder === true;
  // `missing` is the server's word for "not read": it may be linked, or recorded elsewhere.
  const [state, says]: [TurnState, string] = missing ? ['missing', 'not read by this server']
    : item.status === 'tampered' ? ['changed', 'changed since it was added']
    : item.status !== 'ok' || recorded === null ? ['unrecorded', 'no status recorded']
    : FAILED.has(recorded) ? ['failed', recorded]
    : recorded === 'success' ? ['passed', recorded]
    : recorded === 'partial' ? ['partial', recorded]
    : ['unrecorded', recorded];
  const note = missing && text(item.member.capsule_ref)?.includes('@')
    ? 'This server does not follow the recorded location; `nova session show` does.'
    : inSessionFolder
      ? `The capsule is in this session's capsules folder${
        text(item.capsule_dir) ? ` (${item.capsule_dir as string})` : ''}; the run view does not open it.`
      : null;
  return {
    sequence,
    runId: runId as string,
    role: text(role),
    state,
    says,
    durationMs: typeof item.duration_ms === 'number' ? item.duration_ms : null,
    openable: !missing && !inSessionFolder,
    note,
  };
}

/** A total, said as a lower bound when something did not take part in it. */
const bound = (value: string | null, partial: boolean) =>
  (value === null ? 'not recorded' : partial ? `at least ${value}` : value);

export function readSession(result: unknown): SessionDetail | null {
  if (!isRecord(result) || !isRecord(result.session) || !isRecord(result.stats) || !Array.isArray(result.members)) {
    return null;
  }
  const { session, stats } = result;
  const read = result.members.map(readTurn);
  if (read.some((t) => t === null)) return null;
  const turns = (read as Turn[]).sort((a, b) => a.sequence - b.sequence);
  const total = count(stats.turns);
  const number = (v: unknown) => (typeof v === 'number' ? v : null);
  const duration = number(stats.total_duration_ms);
  const tokens = number(stats.total_tokens);
  const cost = isRecord(stats.cost_by_currency)
    ? Object.entries(stats.cost_by_currency)
      .filter((entry): entry is [string, number] => typeof entry[1] === 'number')
      .map(([currency, amount]) => `${amount.toFixed(4)} ${currency}`)
      .join(', ')
    : '';
  // "Not recorded" is said only of what was read: a total that nothing read is unknown.
  const notRead = count(stats.missing) + count(stats.tampered);
  const costNotRead = count(stats.cost_unreadable_members);
  const turnsOf = (n: number) => `${n} ${n === 1 ? 'turn' : 'turns'}`;
  const unknownTokens = notRead > 0 ? `unknown: ${turnsOf(notRead)} not read` : null;
  const unknownCost = costNotRead > 0
    ? `unknown: the cost of ${turnsOf(notRead + costNotRead)} could not be read`
    : unknownTokens;
  return {
    kind: text(session.session_kind) ?? 'kind not recorded',
    createdAt: text(session.created_at) ?? '',
    finalizedAt: text(session.finalized_at),
    userRef: text(session.user_ref),
    turns,
    totalTurns: Math.max(total, turns.length),
    duration: bound(duration === null ? null : formatDuration(duration), count(stats.duration_reported_members) < total),
    tokens: tokens === null && unknownTokens ? unknownTokens : bound(
      tokens === null ? null : String(tokens),
      count(stats.tokens_reported_members) < total || count(stats.calls_without_total_tokens) > 0,
    ),
    cost: !cost && unknownCost ? unknownCost : bound(
      cost || null,
      count(stats.cost_reported_members) < total || count(stats.cost_unpriced_calls) > 0
        || costNotRead > 0,
    ),
  };
}

export const isUnread = (turn: Turn): boolean => UNREAD.has(turn.state);

/** The first turn recorded as failed, and how many turns before it could not be read. */
export function firstFailure(turns: readonly Turn[]): { failure: Turn | null; unreadBefore: number } {
  const at = turns.findIndex((t) => t.state === 'failed');
  return {
    failure: at < 0 ? null : turns[at]!,
    unreadBefore: turns.slice(0, at < 0 ? turns.length : at).filter(isUnread).length,
  };
}

/** A recorded UTC time, to the minute; any other form stays as recorded. */
export function stamp(recorded: string): string {
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})[\d:.]*(?:Z|\+00:00)$/.exec(recorded);
  return match ? `${match[1]} ${match[2]} UTC` : recorded;
}

export interface CopyOnly {
  command: `nova ${string}`;
  line: string;
  why: string;
}

const CHANGES_STATE = 'The console does not yet run commands that change state.';
const NO_FILE = 'The console cannot yet send a file.';

/** The `nova session` commands the view does not run; `show` and `list` are what it shows. */
export function copyOnlyCommands(sessionId: string | null): CopyOnly[] {
  const id = orPlaceholder(sessionId, 'session_id');
  const bundle = placeholder('bundle.zip');
  return [
    {
      command: 'nova session new',
      line: novaCommand('nova session new', {}),
      why: `It creates an empty session. ${CHANGES_STATE}`,
    },
    {
      command: 'nova session add',
      line: novaCommand('nova session add', { args: [id, placeholder('run_id')] }),
      why: `It adds a run to a session. ${CHANGES_STATE}`,
    },
    {
      command: 'nova session replay',
      line: novaCommand('nova session replay', { args: [id] }),
      why: `It replays each turn and writes the result. ${CHANGES_STATE}`,
    },
    {
      command: 'nova session reindex',
      line: novaCommand('nova session reindex', {}),
      why: `It rewrites the session index. ${CHANGES_STATE}`,
    },
    {
      command: 'nova session export',
      line: novaCommand('nova session export', { args: [id], options: [['--output', 'session.zip']] }),
      why: 'It writes a ZIP file where you say. The console cannot yet make or fetch that file.',
    },
    {
      command: 'nova session import',
      line: novaCommand('nova session import', { args: [bundle] }),
      why: `It adds the session of a bundle file you hold. ${NO_FILE}`,
    },
    {
      command: 'nova session verify-bundle',
      line: novaCommand('nova session verify-bundle', { args: [bundle] }),
      why: `It checks a bundle file you hold and changes nothing. ${NO_FILE}`,
    },
  ];
}
