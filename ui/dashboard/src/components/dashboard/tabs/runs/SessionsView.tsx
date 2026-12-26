/**
 * Runs → Sessions (experimental): what `nova session list` and `nova session show` print, on
 * the server's read operations. The turns of a session are in their recorded order, with the
 * first one recorded as failed marked; each opens in the run view, and Back returns to it.
 * The other `nova session` commands are lines to copy, each with the reason.
 *
 * The address holds the whole view: `?tab=runs&sub=sessions&session=<id>&turn=<sequence>`.
 */
import { useEffect, useRef, type RefObject } from 'react';
import { clsx } from 'clsx';
import { api } from '../../../../lib/api';
import {
  isUnavailable, unavailableProps, useCapabilityState, type GatedFeature,
} from '../../../../lib/featureGate';
import {
  copyOnlyCommands, firstFailure, isUnread, readSession, readSessionList, stamp,
  type SessionDetail, type Turn, type TurnState,
} from '../../../../lib/sessionView';
import { formatDuration } from '../../../../lib/chartFormat';
import { novaCommand } from '../../../../lib/shell';
import { useQuery } from '../../../../lib/useQuery';
import { notifyUrlStateChanged, useUrlState, writeUrlParams, type HistoryMode } from '../../../../lib/useUrlState';
import { CapabilityPending } from '../../../ui/CapabilityGate';
import CopyButton from '../../../ui/CopyButton';
import EmptyState from '../../../ui/EmptyState';
import FeatureUnavailable from '../../../ui/FeatureUnavailable';
import LoadError from '../../../ui/LoadError';
import PartNotice from '../../../ui/PartNotice';
import Button from '../../../ui/primitives/Button';
import StatusMark, { type StatusTone } from '../../../ui/primitives/StatusMark';
import { Loading } from '../../helpers';

const GATE: GatedFeature = { capability: 'console_read_session_list', feature: 'Sessions', cli: 'nova session list' };
const UNREADABLE_ANSWER = 'the answer of the server is not in the expected form';

const TONE: Record<TurnState, StatusTone> = {
  passed: 'success', failed: 'failure', partial: 'pending', missing: 'pending', changed: 'pending', unrecorded: 'neutral',
};

function write(updates: Record<string, string | null>, mode: HistoryMode) {
  writeUrlParams(updates, mode);
  notifyUrlStateChanged();
}

function CommandLine({ line }: { line: string }) {
  return (
    <p className="flex flex-wrap items-center gap-2">
      <code className="font-mono text-2xs text-[var(--color-text-muted)] [overflow-wrap:anywhere]">{line}</code>
      <CopyButton text={line} />
    </p>
  );
}

function CopyOnlyList({ sessionId }: { sessionId: string | null }) {
  const rows = copyOnlyCommands(sessionId);
  return (
    <details className="border-t border-[var(--color-border)] pt-3 text-xs">
      <summary className="cursor-pointer text-[var(--color-text)] min-h-6">Copy only commands ({rows.length})</summary>
      <ul className="mt-2 space-y-3">
        {rows.map((row) => (
          <li key={row.command} className="space-y-1">
            <CommandLine line={row.line} />
            <p className="text-[var(--color-text-muted)]">{row.why}</p>
          </li>
        ))}
      </ul>
    </details>
  );
}

function Warnings({ warnings }: { warnings: readonly string[] }) {
  return (
    <>
      {warnings.map((warning) => (
        <PartNotice key={warning} testId="session-warning" shown={warning}>{null}</PartNotice>
      ))}
    </>
  );
}

function SessionList({ refreshTick, selected, onSelect, listRef }: {
  refreshTick: number;
  selected: string;
  onSelect: (id: string) => void;
  listRef: RefObject<HTMLDivElement | null>;
}) {
  const query = useQuery((signal) => api.consoleRead('session-list', {}, signal), [refreshTick]);
  const answer = query.data;
  const sessions = answer ? readSessionList(answer.result) : null;
  const failure = query.error ?? (answer && !sessions ? UNREADABLE_ANSWER : null);
  return (
    <div ref={listRef} className="space-y-2">
      {failure && (
        <LoadError
          what="the session list" error={failure} cli="nova session list" stale={sessions !== null}
          onRetry={query.reload}
        />
      )}
      {!answer && query.loading && <Loading />}
      {answer && <Warnings warnings={answer.warnings} />}
      {sessions && answer?.truncated && (
        <PartNotice testId="session-list-part" shown={`The first ${sessions.length} sessions.`}>
          There are more: <code className="font-mono">nova session list</code> shows all.
        </PartNotice>
      )}
      {sessions && sessions.length === 0 && !answer?.truncated && answer?.warnings.length === 0 && (
        <EmptyState
          variant="inline"
          message="No sessions yet."
          hint={<>A session groups runs. Create one with <code className="font-mono text-[var(--color-text)]">nova session new</code>.</>}
        />
      )}
      {sessions && sessions.length > 0 && (
        <ul aria-label="Sessions" className="divide-y divide-[var(--color-border)]">
          {sessions.map((s) => (
            <li key={s.sessionId}>
              <button
                type="button"
                data-session-id={s.sessionId}
                aria-current={s.sessionId === selected ? 'true' : undefined}
                onClick={() => onSelect(s.sessionId)}
                className={clsx(
                  'w-full text-left px-2 py-2 text-xs border-l-2 hover:bg-[var(--color-surface-hover)]',
                  s.sessionId === selected ? 'border-[var(--color-accent)] bg-[var(--color-bg-sunken)]' : 'border-transparent',
                )}
              >
                <span className="flex justify-between gap-2 text-[var(--color-text)]">
                  <span>{s.kind}</span>{' '}<span>{s.turns} {s.turns === 1 ? 'turn' : 'turns'}</span>
                </span>{' '}
                <span className="block font-mono text-2xs text-[var(--color-text-muted)] [overflow-wrap:anywhere]">{s.sessionId}</span>{' '}
                <span className="block text-2xs text-[var(--color-text-muted)]">
                  created {stamp(s.createdAt)}{s.finalizedAt ? ', finalized' : ''}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <CommandLine line="nova session list" />
    </div>
  );
}

/** What the turns say about where the session first went wrong. */
function Verdict({ session, onOpen }: { session: SessionDetail; onOpen: (turn: Turn) => void }) {
  const { failure, unreadBefore } = firstFailure(session.turns);
  const cut = session.totalTurns > session.turns.length;
  if (failure) {
    return (
      <div className="flex flex-wrap items-center gap-3">
        {failure.openable
          ? <Button variant="primary" onClick={() => onOpen(failure)}>Open first failure</Button>
          : (
            <p className="text-xs text-[var(--color-text)]">
              The first failure is turn {failure.sequence}; the run view cannot open its capsule.
            </p>
          )}
        {unreadBefore > 0 && (
          <p className="text-xs text-[var(--color-text)]">
            {unreadBefore} earlier {unreadBefore === 1 ? 'turn' : 'turns'} could not be read, so this may not be the
            first failure.
          </p>
        )}
      </div>
    );
  }
  if (session.turns.length === 0 && !cut) {
    return <EmptyState variant="inline" message="This session has no turns yet." />;
  }
  return (
    <p className="text-xs text-[var(--color-text)]">
      {cut ? (unreadBefore > 0
          ? `The turns shown that could be read record no failure. ${unreadBefore} of those shown could not be read.`
          : 'The turns shown record no failure.')
        : unreadBefore > 0 ? `The turns that could be read record no failure. ${unreadBefore} could not be read.`
        : 'None of the turns recorded a failure.'}
    </p>
  );
}

function TurnList({ session, current, onOpen }: {
  session: SessionDetail;
  current: string;
  onOpen: (turn: Turn) => void;
}) {
  const { failure } = firstFailure(session.turns);
  return (
    <ol aria-label="Turns, in order" className="divide-y divide-[var(--color-border)] border-y border-[var(--color-border)]">
      {session.turns.map((turn) => (
        <li
          key={turn.sequence}
          aria-current={current === String(turn.sequence) ? 'true' : undefined}
          className={clsx(
            'flex flex-wrap items-center gap-x-3 gap-y-1 px-2 py-1.5 text-xs border-l-2',
            turn === failure
              ? 'border-[var(--color-status-failure)] bg-[var(--color-danger-tint)]'
              : 'border-transparent',
          )}
        >
          <span className="font-mono tabular-nums w-6 shrink-0 text-[var(--color-text-muted)]">{turn.sequence}</span>
          <span className="flex items-center gap-1.5 text-[var(--color-text)]">
            <StatusMark tone={TONE[turn.state]} />
            {turn.says}
          </span>
          <span className="font-mono [overflow-wrap:anywhere] text-[var(--color-text)]">{turn.runId}</span>
          {turn.role && <span className="text-[var(--color-text-muted)]">{turn.role}</span>}
          {turn.durationMs !== null && (
            <span className="font-mono tabular-nums text-[var(--color-text-muted)]">{formatDuration(turn.durationMs)}</span>
          )}
          {turn === failure && <strong className="font-semibold text-[var(--color-text)]">First failure</strong>}
          {turn.openable && (
            <Button
              variant="ghost" size="sm" className="ml-auto" data-turn={turn.sequence}
              aria-label={`Open run, turn ${turn.sequence}`} onClick={() => onOpen(turn)}
            >
              Open run
            </Button>
          )}
          {turn.note && (
            <span className="basis-full text-[var(--color-text-muted)] [overflow-wrap:anywhere]">{turn.note}</span>
          )}
        </li>
      ))}
    </ol>
  );
}

function openRun(turn: Turn) {
  // The entry being left names the turn, so that Back returns to it.
  writeUrlParams({ turn: String(turn.sequence) }, 'replace');
  write({ sub: null, session: null, turn: null, run: turn.runId, view: null, event: null }, 'push');
  document.getElementById('main-content')?.focus({ preventScroll: true });
}

function SessionDetailView({ sessionId, refreshTick, takeFocus, onClose }: {
  sessionId: string;
  refreshTick: number;
  /** The user picked the session here: focus goes to it. */
  takeFocus: boolean;
  onClose: () => void;
}) {
  const query = useQuery(
    (signal) => api.consoleRead('session-show', { session_id: sessionId }, signal),
    [sessionId, refreshTick],
  );
  const answer = query.data;
  const session = answer ? readSession(answer.result) : null;
  const failure = query.error ?? (answer && !session ? UNREADABLE_ANSWER : null);
  const [turn] = useUrlState('turn', '');
  const heading = useRef<HTMLHeadingElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const read = session !== null;
  const line = novaCommand('nova session show', { args: [sessionId] });

  useEffect(() => {
    if (takeFocus) heading.current?.focus();
  }, [takeFocus]);
  // Back from a run, or a link that names a turn: the focus goes to that turn, once.
  const returned = useRef(false);
  useEffect(() => {
    if (!read || returned.current || !turn) return;
    returned.current = true;
    box.current?.querySelector<HTMLElement>(`[data-turn="${CSS.escape(turn)}"]`)?.focus();
  }, [read, turn]);

  const failed = session?.turns.filter((t) => t.state === 'failed').length ?? 0;
  const unread = session?.turns.filter(isUnread).length ?? 0;

  return (
    <div ref={box} className="space-y-3">
      <Button variant="ghost" size="sm" className="lg:hidden" onClick={onClose}>All sessions</Button>
      <h2 ref={heading} tabIndex={-1} className="text-sm font-semibold text-[var(--color-text)] [overflow-wrap:anywhere]">
        Session <span className="font-mono font-normal">{sessionId}</span>
      </h2>
      {failure && (
        <LoadError what="the session" error={failure} cli={line} stale={read} onRetry={query.reload} />
      )}
      {!answer && query.loading && <Loading />}
      {session && (
        <>
          <p data-testid="session-summary" className="flex flex-wrap gap-x-4 text-xs text-[var(--color-text-muted)]">
            <span>{session.kind}</span>
            <span>{session.totalTurns} {session.totalTurns === 1 ? 'turn' : 'turns'}</span>
            {failed > 0 && <span className="text-[var(--color-status-failure)]">{failed} failed</span>}
            {unread > 0 && <span>{unread} not read</span>}
            {session.duration !== 'not recorded' && <span>{session.duration}</span>}
          </p>
          <Warnings warnings={answer!.warnings} />
          {session.totalTurns > session.turns.length && (
            <PartNotice testId="session-turns-part" shown={`The first ${session.turns.length} of ${session.totalTurns} turns.`}>
              Failures are counted among these.
            </PartNotice>
          )}
          <Verdict session={session} onOpen={openRun} />
          <TurnList session={session} current={turn} onOpen={openRun} />
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
            {[
              ['Created', stamp(session.createdAt)],
              ['Finalized', session.finalizedAt ? stamp(session.finalizedAt) : 'no'],
              ['User reference', session.userRef ?? 'not recorded'],
              ['Total tokens', session.tokens],
              ['Recorded cost', session.cost],
            ].map(([name, value]) => (
              <div key={name} className="contents">
                <dt className="text-[var(--color-text-muted)]">{name}</dt>
                <dd className="font-mono text-[var(--color-text)] [overflow-wrap:anywhere]">{value}</dd>
              </div>
            ))}
          </dl>
          <p className="text-xs text-[var(--color-text-muted)]">
            A turn is matched to its capsule by the digest of capsule.yaml. No seal or signature is checked here.
          </p>
          <CommandLine line={line} />
        </>
      )}
    </div>
  );
}

export default function SessionsView({ refreshTick, onShowRuns }: { refreshTick: number; onShowRuns: () => void }) {
  const served = useCapabilityState(GATE.capability);
  const [sessionId] = useUrlState('session', '');
  const picked = useRef(false);
  const shown = useRef(sessionId);
  const list = useRef<HTMLDivElement>(null);
  const detail = useRef<HTMLElement>(null);

  // "All sessions", or the browser's Back and Forward: what held the focus may have left the
  // page. It goes to the session now open, or to the row of the one just closed.
  useEffect(() => {
    const left = shown.current;
    shown.current = sessionId;
    if (left === sessionId || (document.activeElement && document.activeElement !== document.body)) return;
    if (sessionId) detail.current?.querySelector<HTMLElement>('h2')?.focus();
    else list.current?.querySelector<HTMLElement>(`[data-session-id="${CSS.escape(left)}"]`)?.focus();
  }, [sessionId]);

  const header = (title: string) => (
    <div className="flex items-center justify-between gap-3">
      <h2 className="text-xs font-medium text-[var(--color-text)]">{title}</h2>
      <Button variant="ghost" size="sm" onClick={onShowRuns}>Runs</Button>
    </div>
  );

  if (served.state === 'pending') return <CapabilityPending />;
  if (isUnavailable(served)) {
    return (
      <div className="space-y-3">
        {header('Sessions')}
        <FeatureUnavailable
          {...unavailableProps(GATE, served)}
          {...(served.state === 'not-enabled' ? {
            reason: 'this server was started without --console-read, so it does not run the session reads.',
            enable: 'nova serve --experimental --console-read',
          } : {})}
        />
        <CopyOnlyList sessionId={null} />
      </div>
    );
  }

  return (
    <div className="grid grid-cols-1 lg:grid-cols-[320px_minmax(0,1fr)] gap-4 items-start">
      {/* Below lg the view is one step at a time: the list, or the open session. */}
      <aside
        aria-label="Session list"
        className={clsx(
          'rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-3 space-y-2 lg:overflow-y-auto lg:max-h-[calc(100vh-6rem)]',
          sessionId && 'max-lg:hidden',
        )}
      >
        {header('Sessions')}
        <SessionList
          refreshTick={refreshTick}
          selected={sessionId}
          listRef={list}
          onSelect={(id) => {
            picked.current = true;
            write({ session: id, turn: null }, 'push');
          }}
        />
      </aside>
      <section ref={detail} aria-label="Session" className="min-w-0 space-y-3">
        {sessionId ? (
          <SessionDetailView
            key={sessionId}
            sessionId={sessionId}
            refreshTick={refreshTick}
            takeFocus={picked.current}
            onClose={() => {
              picked.current = false;
              write({ session: null, turn: null }, 'push');
            }}
          />
        ) : (
          <p className="text-xs text-[var(--color-text-muted)]">Choose a session to see its turns in order.</p>
        )}
        <CopyOnlyList sessionId={sessionId || null} />
      </section>
    </div>
  );
}
