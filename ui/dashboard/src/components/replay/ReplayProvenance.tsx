/**
 * Recorded replay results of one run, with their outcome provenance (issue #269,
 * second slice). Read from `GET /api/runs/{id}/replayability` → `recorded_replays`:
 * each result's fidelity verdict exactly as `replay_result.yaml` records it, the
 * counters of what was not served or not observed, and — for a mocked replay — one
 * row per call from the replay capsule: served from the capsule, ran live, refused or
 * unmatched. Read-only: nothing here starts, repeats or deletes a replay.
 *
 * Third slice: a call served from the capsule links to the recorded event it was served
 * from, in this run's Events view (the shared `?run=`/`?event=` investigation context,
 * #255). A call the replay did not serve is a placeholder the run never recorded, so it
 * gets no link.
 *
 * Each result links to the comparison of the run and that replay in the Diff tab when the
 * server says it can open it, and says why not otherwise.
 */
import { useId, useState, type MouseEvent } from 'react';
import Badge from '../ui/primitives/Badge';
import LoadError from '../ui/LoadError';
import type { RecordedReplay, ReplayCallProvenance, ReplayabilityView } from '../../lib/api';
import { applyInvestigation, isValidRunId } from '../../lib/investigationContext';
import { diffHref, type DiffPair } from '../../lib/diffUrlState';
import { notifyUrlStateChanged } from '../../lib/useUrlState';
import { novaCommand, pathWord } from '../../lib/shell';
import BoundaryList from './BoundaryList';
import { appliedBoundary } from './boundary';
import {
  callsOf, checkOutcome, comparisonView, faithfulCaveats, incompleteCoverage, notServedRows, provenanceLabel, missingComparisons, recordedEventKey, uncheckedOf, uncomparedFiles, verdictView,
} from './provenance';
import EmptyState from '../ui/EmptyState';
import PartNotice from '../ui/PartNotice';

const LABEL = 'text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-mono';
const LINK = 'text-[var(--color-accent)] hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-accent)] rounded';

/** A modified click (new tab/window, download) is the browser's, not ours. */
function isPlainLeftClick(e: MouseEvent): boolean {
  return e.button === 0 && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey;
}

/**
 * `history.state` key naming the recorded replay (its `replay_dir`) a link was followed
 * from, so Back reopens that entry rather than the newest. Kept in history state, not in
 * the URL: it is a per-tab return hint, not part of a shareable view.
 */
export const REPLAY_RETURN_STATE_KEY = 'novafabricReplayReturn';

/** The replay entry to reopen on Back, from `history.state`; null when none is recorded. */
export function readReplayReturn(): string | null {
  if (typeof window === 'undefined') return null;
  const state: unknown = window.history.state;
  if (!state || typeof state !== 'object') return null;
  const value = (state as Record<string, unknown>)[REPLAY_RETURN_STATE_KEY];
  return typeof value === 'string' && value !== '' ? value : null;
}

/** Note in the current history entry that Back to it reopens the entry of *replayDir*. */
function rememberReplayReturn(replayDir: string): void {
  const prior: unknown = window.history.state;
  const base = prior && typeof prior === 'object' ? (prior as Record<string, unknown>) : {};
  window.history.replaceState({ ...base, [REPLAY_RETURN_STATE_KEY]: replayDir }, '', window.location.href);
}

/**
 * The link to the recorded event, built from the current query so a new tab or a copied
 * link keeps the Runs list filters (`q`, `status`, …). `applyInvestigation` drops the
 * connection token and other investigations' keys; null when the context is unusable.
 */
export function recordedEventHref(runId: string, eventKey: string): string | null {
  const search = typeof window === 'undefined' ? '' : window.location.search;
  const pathname = typeof window === 'undefined' ? '/dashboard/' : window.location.pathname;
  try {
    return `${pathname}?${applyInvestigation(new URLSearchParams(search), 'events', { runId, eventKey }).toString()}`;
  } catch {
    return null;
  }
}

/** The Events view's list (EventInspector), and its "event not in this capsule" notice. */
const EVENTS_LIST_SELECTOR = '[role="listbox"][aria-label="Run events in recorded order"]';
const EVENT_MISSING_SELECTOR = '[data-testid="event-missing"]';
const FOCUS_POLL_MS = 16;
const FOCUS_POLL_MAX = 60;

/**
 * After the in-app switch to the Events view, move focus there (WCAG 2.4.3): the link
 * that had focus is gone with the replay workspace. Focus goes to the "not in this
 * capsule" notice when the Events view shows one, else to the event list, whose active
 * option is the linked event (scrolled into view). Bounded polling, since the view
 * renders after the URL-state notification; it stops without moving focus when the
 * user has already focused something else or left the Events view.
 */
export function focusEventsViewWhenShown(
  origin: Element | null = null,
  maxPolls: number = FOCUS_POLL_MAX,
  intervalMs: number = FOCUS_POLL_MS,
): void {
  let polls = 0;
  const tick = () => {
    if (new URLSearchParams(window.location.search).get('view') !== 'events') return;
    const active = document.activeElement;
    // The link clicked may still hold focus until the view re-renders: that is not a
    // choice the user made, so keep waiting; anything else focused is, so stop.
    const focusFree = !active || active === document.body || !active.isConnected || active === origin;
    if (!focusFree) return;
    const missing = document.querySelector<HTMLElement>(EVENT_MISSING_SELECTOR);
    const list = document.querySelector<HTMLElement>(EVENTS_LIST_SELECTOR);
    if (missing) {
      if (!missing.hasAttribute('tabindex')) missing.setAttribute('tabindex', '-1');
      missing.focus();
      return;
    }
    if (list) {
      list.focus();
      const option = list.querySelector<HTMLElement>('[role="option"][aria-selected="true"]');
      if (option && typeof option.scrollIntoView === 'function') option.scrollIntoView({ block: 'nearest' });
      return;
    }
    if (++polls < maxPolls) window.setTimeout(tick, intervalMs);
  };
  window.setTimeout(tick, 0);
}

/**
 * Open the recorded event in this run's Events view, in the app. The view is a history
 * entry (ADR-0232 D2), so Back returns to the replay workspace, with the entry the link
 * was in (*replayDir*) open again. Returns false, changing nothing, when the context
 * cannot be written (the link then navigates as a page load).
 */
export function openRecordedEvent(runId: string, eventKey: string, replayDir?: string): boolean {
  const href = recordedEventHref(runId, eventKey);
  if (href === null) return false;
  const origin = document.activeElement;
  if (replayDir) rememberReplayReturn(replayDir);
  window.history.pushState({}, '', `${href}${window.location.hash}`);
  // pushState does not fire popstate; the Runs tab reads `view` and `event` on this event.
  notifyUrlStateChanged();
  focusEventsViewWhenShown(origin);
  return true;
}

/** Why a call row has no recorded event to open (read by screen readers). */
function noEventReason(call: ReplayCallProvenance): string {
  if (call.provenance === 'served') return 'no recorded event to open: the served record carries no record ID';
  return 'no recorded event: the replay wrote this placeholder, the run never recorded this call';
}

function RecordedEventCell({ runId, call, index, replayDir }: {
  runId: string; call: ReplayCallProvenance; index: number; replayDir: string;
}) {
  const eventKey = recordedEventKey(call);
  const href = eventKey !== null && isValidRunId(runId) ? recordedEventHref(runId, eventKey) : null;
  if (eventKey === null || href === null) {
    return (
      <span className="text-[var(--color-text-faint)]">
        <span aria-hidden="true">—</span>
        <span className="sr-only">{eventKey === null ? noEventReason(call) : 'no run to open'}</span>
      </span>
    );
  }
  return (
    <a
      href={href}
      className={LINK}
      data-testid="replay-call-event-link"
      onClick={e => {
        if (!isPlainLeftClick(e)) return;
        if (openRecordedEvent(runId, eventKey, replayDir)) e.preventDefault();
      }}
    >
      Open in Events
      <span className="sr-only">
        {`: the recorded ${call.stream} call ${index + 1}${call.name ? ` (${call.name})` : ''} this replay served`}
      </span>
    </a>
  );
}

function CallsTable({ replay, runId }: { replay: RecordedReplay; runId: string }) {
  const calls = callsOf(replay);
  if (replay.calls_state === 'over_limit' || replay.calls_state === 'invalid') {
    return (
      <p role="alert" className="text-xs text-[var(--color-status-pending)]">
        Per-call provenance is unavailable: {replay.calls_error ?? replay.calls_state}. The counts above still apply.
      </p>
    );
  }
  if (replay.calls_state === 'absent') {
    return (
      <p className="text-xs text-[var(--color-text-muted)]">
        {replay.mode === 'mocked'
          ? 'This result has no replay capsule beside it (written before replay capsules existed), so per-call provenance was not recorded.'
          : 'Per-call provenance is recorded only by mocked replays, which write a replay capsule beside the result.'}
      </p>
    );
  }
  if (calls.length === 0) {
    return <p className="text-xs text-[var(--color-text-muted)]">The replay capsule records no model or tool call.</p>;
  }
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <caption className="sr-only">Per-call provenance of replay {replay.replay_id}</caption>
        <thead>
          <tr className="text-left">
            <th scope="col" className={`${LABEL} py-1 pr-3`}>#</th>
            <th scope="col" className={`${LABEL} py-1 pr-3`}>Call</th>
            <th scope="col" className={`${LABEL} py-1 pr-3`}>Name</th>
            <th scope="col" className={`${LABEL} py-1 pr-3`}>Provenance</th>
            <th scope="col" className={`${LABEL} py-1 pr-3`}>Surface</th>
            {runId !== '' && <th scope="col" className={`${LABEL} py-1`}>Recorded event</th>}
          </tr>
        </thead>
        <tbody>
          {calls.map((call, i) => {
            const label = provenanceLabel(call);
            return (
              <tr key={`${call.stream}-${call.call_id ?? i}-${i}`} className="border-t border-[var(--color-border)]">
                <td className="py-1 pr-3 font-mono text-[var(--color-text-faint)]">{i + 1}</td>
                <td className="py-1 pr-3 font-mono text-[var(--color-text-muted)]">{call.stream}</td>
                <td className="py-1 pr-3 font-mono text-[var(--color-text)] break-all">
                  {call.name ?? <span className="text-[var(--color-text-faint)]">not recorded</span>}
                  {call.provider ? <span className="text-[var(--color-text-faint)]"> ({call.provider})</span> : null}
                  {call.mutation_class ? <span className="text-[var(--color-text-faint)]"> · {call.mutation_class}</span> : null}
                </td>
                <td className="py-1 pr-3">
                  <Badge tone={label.tone}>{label.text}</Badge>
                  <span className="sr-only"> — {label.detail}</span>
                </td>
                <td className="py-1 pr-3 font-mono text-[var(--color-text-muted)]">{call.surface ?? '—'}</td>
                {runId !== '' && (
                  <td className="py-1"><RecordedEventCell runId={runId} call={call} index={i} replayDir={replay.replay_dir} /></td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
      {replay.calls_not_listed > 0 && (
        <p className="mt-1 text-xs text-[var(--color-text-faint)]">
          {replay.calls_not_listed} more call{replay.calls_not_listed === 1 ? '' : 's'} not listed here.
        </p>
      )}
    </div>
  );
}

/** The link to the comparison of the run and *replay*, or why there is none. */
function CompareLink({ replay, runId, onCompare }: {
  replay: RecordedReplay; runId: string; onCompare?: (pair: DiffPair) => void;
}) {
  const { openable, reason } = comparisonView(replay);
  const pair = { a: runId, b: replay.replay_id };
  const href = openable ? diffHref(pair) : null;
  if (href === null) {
    return (
      <EmptyState variant="line" message={<>
        No comparison to open: {reason ?? 'the ID of the run or of the replay cannot be used in a link'}.
      </>} testId="replay-compare-reason" />
    );
  }
  return (
    <p className="text-xs">
      <a
        href={href}
        className={LINK}
        data-testid="replay-compare-link"
        onClick={e => {
          // Without a handler, or with a modified click, the browser follows the link.
          if (!onCompare || !isPlainLeftClick(e)) return;
          e.preventDefault();
          rememberReplayReturn(replay.replay_dir);
          onCompare(pair);
        }}
      >
        Compare this replay with the recorded run
        <span className="sr-only">{`: replay ${replay.replay_id}, opens the Diff view`}</span>
      </a>
    </p>
  );
}

function ReplayEntry({ replay, capsuleRef, runId, open, onCompare }: {
  replay: RecordedReplay; capsuleRef: string; runId: string; open: boolean;
  onCompare?: (pair: DiffPair) => void;
}) {
  const verdict = verdictView(replay);
  const caveats = faithfulCaveats(replay);
  const notServed = notServedRows(replay);
  const checks = Array.isArray(replay.fidelity?.checks) ? replay.fidelity.checks : [];
  const unchecked = uncheckedOf(replay);
  const missing = missingComparisons(replay);
  const uncompared = uncomparedFiles(replay);
  const coverage = incompleteCoverage(replay);
  // Null for a re-run: its per-call rows below say what was served, live or refused.
  const boundary = appliedBoundary(replay.mode, replay.status);
  // Mocked and intervention replays write a capsule beside the result (`nova diff` input).
  const canCompare = capsuleRef !== '' && (replay.mode === 'mocked' || replay.mode === 'intervention')
    && replay.comparison?.state !== 'no_capsule';
  return (
    <li className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)]">
      <details open={open}>
        <summary className="cursor-pointer px-3 py-2 text-xs flex flex-wrap items-center gap-2">
          <code className="font-mono text-[var(--color-text)] break-all">{replay.replay_id}</code>
          <span className="font-mono uppercase text-[var(--color-text-faint)]">{replay.mode ?? 'mode not recorded'}</span>
          <span className="text-[var(--color-text-muted)]">status {replay.status ?? 'not recorded'}</span>
          {verdict.label
            ? <Badge tone={verdict.tone}>fidelity: {verdict.label}</Badge>
            : <Badge tone="neutral">no fidelity verdict</Badge>}
          {/* Beside the verdict, so a collapsed entry does not hide it. */}
          {missing.length > 0 && <span className="text-[var(--color-status-pending)]">not compared: {missing.join(', ')}</span>}
          {uncompared > 0 && <span className="text-[var(--color-status-pending)]">not compared: {uncompared} recorded file(s)</span>}
          {coverage !== null && <span className="text-[var(--color-status-pending)]">network coverage: {coverage}</span>}
          {replay.start_time && <span className="text-[var(--color-text-faint)] font-mono">{replay.start_time}</span>}
        </summary>
        <div className="px-3 pb-3 space-y-3">
          <p className="text-xs text-[var(--color-text-muted)]">
            {verdict.label ? <><strong className="text-[var(--color-text)]">{verdict.label}</strong>: {verdict.meaning}</> : verdict.meaning}
            {' '}The process status (<code className="font-mono">{replay.status ?? '?'}</code>) is how the replayed
            command ended; the verdict is whether it reproduced the recorded run.
          </p>
          {runId !== '' && <CompareLink replay={replay} runId={runId} onCompare={onCompare} />}
          {boundary && <BoundaryList boundary={boundary} label="What this replay ran" />}
          {replay.fidelity?.reason && (
            <p className="text-xs text-[var(--color-text-muted)]">Reason: {replay.fidelity.reason}</p>
          )}
          {caveats.map(c => (
            <p key={c} role="note" className="text-xs text-[var(--color-status-pending)]">{c}</p>
          ))}
          {unchecked.length > 0 && (
            <p className="text-xs text-[var(--color-text-muted)]">
              Listed by the result as not compared (see the check below):{' '}
              {unchecked.map((u, i) => <span key={u}>{i ? ', ' : ''}<code className="font-mono">{u}</code></span>)}
            </p>
          )}
          {replay.divergence_reason && (
            <p className="text-xs text-[var(--color-text-muted)]">Divergence: {replay.divergence_reason}</p>
          )}

          {checks.length > 0 && (
            <div>
              <h4 className={`${LABEL} mb-1`}>Fidelity checks, as recorded</h4>
              <ul className="space-y-1 text-xs">
                {checks.map((c, i) => {
                  const outcome = checkOutcome(c.equal);
                  return (
                    <li key={`${c.name}-${i}`} className="flex flex-wrap items-center gap-2">
                      <code className="font-mono text-[var(--color-text)]">{c.name}</code>
                      <Badge tone={outcome.tone}>{outcome.text}</Badge>
                      {c.advisory ? <span className="text-[var(--color-text-faint)]">advisory — never decides the verdict</span> : null}
                      {c.finding === 'no_file_effects' ? <span className="text-[var(--color-text-muted)]">no file effects recorded (complete record)</span> : null}
                      {c.note ? <span className="text-[var(--color-text-muted)]">{c.note}</span> : null}
                      {Array.isArray(c.excluded) && c.excluded.length > 0 ? (
                        <span className="text-[var(--color-text-muted)] break-all">
                          excluded from the comparison: {c.excluded.slice(0, 5).map(e => `${e.path} (${e.rule})`).join(', ')}
                          {c.excluded.length > 5 ? ` (+${c.excluded.length - 5} more)` : ''}
                        </span>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            </div>
          )}

          <div>
            <h4 className={`${LABEL} mb-1`}>Not served or not observed</h4>
            {notServed.length === 0 ? (
              <p className="text-xs text-[var(--color-text-faint)]">Not reported by this result.</p>
            ) : (
              <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs font-mono">
                {notServed.map(r => (
                  <li key={r.key}>
                    <span className={r.value > 0 ? 'text-[var(--color-status-pending)]' : 'text-[var(--color-text)]'}>{r.value}</span>{' '}
                    <span className="text-[var(--color-text-muted)]">{r.label}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div>
            <h4 className={`${LABEL} mb-1`}>Per-call provenance</h4>
            {runId !== '' && replay.calls_state === 'present' && callsOf(replay).length > 0 && (
              <p className="mb-1 text-xs text-[var(--color-text-muted)] max-w-prose">
                A call served from the capsule opens the recorded event it was served from in this
                run&apos;s Events view (Back returns here). A call the replay did not serve has no
                recorded event: the run never recorded it.
              </p>
            )}
            <CallsTable replay={replay} runId={runId} />
          </div>

          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
            <dt className="text-[var(--color-text-faint)]">result</dt>
            <dd className="font-mono text-[var(--color-text-muted)] break-all">{replay.replay_dir}</dd>
            {canCompare && (
              <>
                <dt className="text-[var(--color-text-faint)]">compare</dt>
                <dd className="font-mono text-[var(--color-text-muted)] break-all select-all">
                  {novaCommand('nova diff', { args: [pathWord(capsuleRef), pathWord(replay.replay_dir)] })}
                </dd>
              </>
            )}
          </dl>
        </div>
      </details>
    </li>
  );
}

export interface ReplayProvenanceProps {
  view: ReplayabilityView | null;
  loading: boolean;
  /** The original capsule's directory, for the compare command; '' hides that command. */
  capsuleRef: string;
  /** The source run, for links to its recorded events and comparisons; omitted = no links. */
  runId?: string;
  /** Opens the comparison in the app; without it the link navigates as a page load. */
  onCompare?: (pair: DiffPair) => void;
}

export default function ReplayProvenance({ view, loading, capsuleRef, runId = '', onCompare }: ReplayProvenanceProps) {
  const headingId = useId();
  const replays = Array.isArray(view?.recorded_replays) ? view.recorded_replays : undefined;
  // Directories past the server's scan bound were never examined: an older replay may exist.
  const notScanned = typeof view?.recorded_replays_dirs_not_scanned === 'number' ? view.recorded_replays_dirs_not_scanned : 0;
  // Back from a recorded event reopens the entry its link was in; otherwise the newest.
  const [returnTo] = useState(readReplayReturn);
  const reopen = returnTo !== null && replays?.some(r => r.replay_dir === returnTo) ? returnTo : null;
  return (
    <section aria-labelledby={headingId} className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <h3 id={headingId} className="text-sm font-medium text-[var(--color-text)]">Recorded replays</h3>
      <p className="text-xs text-[var(--color-text-muted)] max-w-prose">
        Replay results already written for this run (in <code className="font-mono">$NOVAFABRIC_HOME/replays</code> or
        beside the capsule), newest first. Each verdict is shown as the replay recorded it, except that one lacking a
        required comparison reads not_compared; nothing is re-run. A replay that is still running is listed when it ends.
      </p>
      {loading && <p className="text-xs text-[var(--color-text-muted)]">Looking for recorded replays…</p>}
      {/* A failed read (server unreachable after a reload, refused) must not look like "none". */}
      {!loading && !view && (
        <p className="text-xs text-[var(--color-text-muted)]">
          The report could not be read, so whether any replay of this run was recorded is unknown.
        </p>
      )}
      {!loading && view && replays === undefined && (
        <p className="text-xs text-[var(--color-text-muted)]">This server does not report recorded replays.</p>
      )}
      {!loading && view?.recorded_replays_error && (
        <LoadError what="the recorded replays" error={view.recorded_replays_error} note="Whether any exist is unknown." />
      )}
      {!loading && replays && replays.length === 0 && !view?.recorded_replays_error && notScanned === 0 && (
        <EmptyState variant="line" message={<>
          No replay of this run has been recorded where this server looks. A replay written with{' '}
          <code className="font-mono">--output-dir</code> elsewhere is not listed.
        </>} />
      )}
      {!loading && replays && replays.length > 0 && (
        <ul aria-label="Recorded replays" className="space-y-2">
          {replays.map((r, i) => <ReplayEntry key={`${r.replay_dir}`} replay={r} capsuleRef={capsuleRef} runId={runId} onCompare={onCompare} open={reopen === null ? i === 0 : r.replay_dir === reopen} />)}
        </ul>
      )}
      {!loading && (view?.recorded_replays_not_listed ?? 0) > 0 && (
        <p className="text-xs text-[var(--color-text-faint)]">
          {view?.recorded_replays_not_listed} older replay{view?.recorded_replays_not_listed === 1 ? '' : 's'} not listed.
        </p>
      )}
      {!loading && notScanned > 0 && !view?.recorded_replays_error && (
        <div role="note">
          <PartNotice testId="replays-part" shown="Not every directory was examined.">
            {replays && replays.length === 0 ? 'No replay of this run was found in the directories examined, but ' : ''}
            {notScanned} older director{notScanned === 1 ? 'y was' : 'ies were'} not examined (the server reads only the
            newest names per directory), so older replays of this run may not be listed.
          </PartNotice>
        </div>
      )}
    </section>
  );
}
