/**
 * Event inspector (issue #268, first slice): the run's model calls, HTTP
 * attempts and tool calls as one time-ordered list, and the selected event's
 * fields — each marked *captured* (read verbatim from the capsule) or
 * *derived* (computed by this view) — with the record's provenance, masked
 * values and related calls.
 *
 * Data: only the capsule `GET /api/runs/{id}` already returned. The selected
 * event lives in the URL (`?event=`), so a link opens on the same event; a
 * link to an event this capsule does not hold says so instead of picking
 * another one silently.
 *
 * Keyboard: the list is a listbox. ↑/↓ (and j/k, unless single-key shortcuts
 * are off) move the selection, Home/End jump to the ends. Those keys are kept
 * inside the list, so they do not also move the run selection.
 *
 * Long runs: the list mounts a window of at most `EVENT_WINDOW_MAX` rows.
 * "Show more" / "Show earlier" move it a page at a time, and a selection
 * outside it (keys, a link, a related call) moves the window to that row.
 */
import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from 'react';
import { clsx } from 'clsx';
import type { FullCapsule } from '../../../../lib/api';
import { singleKeyShortcutsEnabled } from '../../../../lib/shortcuts';
import StatusPill from '../../../ui/primitives/StatusPill';
import Button from '../../../ui/primitives/Button';
import EmptyState from '../../../ui/EmptyState';
import {
  PROVENANCE_HELP, PROVENANCE_LABEL, STREAM_LABEL, notHeldReason, observedFailures, runEventsFor, unreadCallLines,
  type RunEvent,
} from './eventModel';
import { clampWindow, showEarlier, showLater, windowIncluding, type RowWindow } from './eventWindow';
import { firstFailureTarget, notDrawnReason, traceHasRootSpan } from './traceSync';
import { contentParts, isWithheldText } from './eventContent';
import { unloadedCalls } from './runPages';
import { EVENT_LIST_ID } from './useRunFocus';
import { QUIET_TEXT_ON_TINT } from '../../../../lib/quietText';

/** Rows added per "Show more" / "Show earlier"; the first page of a run. */
export const EVENT_PAGE = 200;
/** Most rows the list mounts at once, however many events the run holds. */
export const EVENT_WINDOW_MAX = 1000;
/** The raw record is shown up to this many characters. */
const RAW_MAX_CHARS = 64 * 1024;

const STREAM_FILE: Record<RunEvent['stream'], string> = {
  model: 'model-calls.jsonl',
  transport: 'model-calls.jsonl (transport record)',
  tool: 'tool-calls.jsonl',
};

function optionId(key: string): string {
  return `run-event-${key.replace(/[^A-Za-z0-9_-]/g, '_')}`;
}

function fmtOffset(ms: number | null, t0: number | null): string {
  if (ms === null || t0 === null) return 'time unknown';
  const d = ms - t0;
  return d < 1000 ? `+${d} ms` : `+${(d / 1000).toFixed(2)} s`;
}

function SourceTag({ source }: { source: 'captured' | 'derived' }) {
  return (
    <span
      className={clsx(
        'ml-1.5 text-[9px] uppercase tracking-wider px-1 py-px rounded border',
        source === 'captured'
          ? 'border-[var(--color-border)] text-[var(--color-text-faint)]'
          : 'border-[var(--color-border-strong)] text-[var(--color-state-derived)]',
      )}
    >
      {source}
    </span>
  );
}

function Field({ label, source, children }: { label: string; source: 'captured' | 'derived'; children: ReactNode }) {
  return (
    <div className="grid sm:grid-cols-[8.5rem_1fr] gap-x-2 gap-y-0.5 py-1 text-xs min-w-0">
      <dt className="text-[var(--color-text-faint)]">
        {label}
        <SourceTag source={source} />
      </dt>
      <dd className={clsx('min-w-0 break-words', source === 'captured' ? 'text-[var(--color-state-captured)]' : 'text-[var(--color-text)]')}>
        {children}
      </dd>
    </div>
  );
}

function NotRecorded({ children = 'not recorded' }: { children?: ReactNode }) {
  return <span className="italic text-[var(--color-state-unknown)]">{children}</span>;
}

function ProvenanceBadge({ event }: { event: RunEvent }) {
  return (
    <span
      title={PROVENANCE_HELP[event.provenance]}
      className={clsx(
        'shrink-0 text-[9px] uppercase tracking-wider px-1 py-px rounded border',
        event.provenance === 'recorded'
          ? 'border-[var(--color-border)] text-[var(--color-text-faint)]'
          : 'border-[color-mix(in_oklab,var(--color-status-pending)_45%,transparent)] text-[var(--color-status-pending)]',
      )}
    >
      {PROVENANCE_LABEL[event.provenance]}
      {event.replayPlaceholder ? ` · ${event.replayPlaceholder}` : ''}
    </span>
  );
}

function outcomeText(ev: RunEvent): string {
  if (ev.outcome === 'ok') return 'ok';
  if (ev.outcome === 'failed') return 'failed';
  return ev.replayPlaceholder === 'live' ? 'outcome not observed' : 'outcome unknown';
}

function RawRecord({ record }: { record: Record<string, unknown> }) {
  const [open, setOpen] = useState(false);
  const text = useMemo(() => (open ? JSON.stringify(record, null, 2) : ''), [open, record]);
  return (
    <div className="pt-2">
      <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen(o => !o)}>
        {open ? 'Hide record as stored' : 'Show record as stored'}
      </Button>
      {open && (
        <>
          <pre className="mt-1 max-h-80 overflow-auto rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-2 text-[10px] font-mono whitespace-pre-wrap break-all">
            {text.length > RAW_MAX_CHARS ? text.slice(0, RAW_MAX_CHARS) : text}
          </pre>
          {text.length > RAW_MAX_CHARS && (
            <p className="text-[10px] text-[var(--color-text-faint)]">
              Showing the first {RAW_MAX_CHARS.toLocaleString()} of {text.length.toLocaleString()} characters.
            </p>
          )}
        </>
      )}
    </div>
  );
}

function RelatedButton({ id, notHeld, byRecordId, onSelect }: {
  id: string;
  /** Why an id may have no event here. */
  notHeld: string;
  byRecordId: Map<string, RunEvent>;
  onSelect: (key: string) => void;
}) {
  const target = byRecordId.get(id);
  if (!target) {
    return <span className="font-mono">{id} <NotRecorded>({notHeld})</NotRecorded></span>;
  }
  return (
    <button
      type="button"
      onClick={() => onSelect(target.key)}
      className="font-mono text-[var(--color-accent)] hover:underline text-left"
    >
      {STREAM_LABEL[target.stream]} {target.label} ({id})
    </button>
  );
}

function EventDetail({ event, notHeld, byRecordId, onSelect, hasRootSpan, onShowInTrace }: {
  event: RunEvent;
  notHeld: string;
  byRecordId: Map<string, RunEvent>;
  onSelect: (key: string) => void;
  hasRootSpan: boolean;
  onShowInTrace?: (key: string) => void;
}) {
  const notDrawn = notDrawnReason(event, hasRootSpan);
  const triggeredTools = [...byRecordId.values()].filter(
    ev => ev.stream === 'tool' && event.recordId !== null && ev.agentCallId === event.recordId,
  );
  const choiceIds = [...new Set([...event.toolChoiceIds, ...triggeredTools.map(t => t.recordId as string)])];
  return (
    <section aria-label="Event detail" className="min-w-0 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-3">
      <h4 className="text-xs font-medium text-[var(--color-text)] flex items-center gap-2 flex-wrap">
        <StatusPill status={event.outcome === 'unknown' ? null : event.outcome === 'ok' ? 'success' : 'failure'} variant="dot" />
        <span>{STREAM_LABEL[event.stream]}</span>
        <code className="font-mono">{event.label}</code>
        <ProvenanceBadge event={event} />
      </h4>
      <dl className="mt-2 divide-y divide-[var(--color-border)]">
        <Field label="Provenance" source="derived">
          {PROVENANCE_LABEL[event.provenance]} — {PROVENANCE_HELP[event.provenance]}
        </Field>
        <Field label="Source file" source="captured">
          <code className="font-mono">{STREAM_FILE[event.stream]}</code>, record #{event.index + 1}
        </Field>
        <Field label="Record id" source="captured">
          {event.recordId ? <code className="font-mono">{event.recordId}</code> : <NotRecorded />}
        </Field>
        <Field label="Status" source="captured">
          {event.status ? <code className="font-mono">{event.status}</code> : <NotRecorded />}
        </Field>
        <Field label="Outcome" source="derived">{outcomeText(event)}</Field>
        <Field label="Started at" source="captured">
          {event.startedAt ? <code className="font-mono">{event.startedAt}</code> : <NotRecorded />}
          {event.startedAt && event.startedMs === null && <NotRecorded> (not a readable time)</NotRecorded>}
        </Field>
        <Field label="Duration" source="captured">
          {event.durationMs !== null
            ? `${event.durationMs} ms`
            : <NotRecorded>{event.durationWithheld ? "withheld by the run's content policy" : 'not recorded'}</NotRecorded>}
        </Field>
        <Field label="Severity" source="captured">
          {event.logLevel
            ? <>{event.logLevel}{event.logLevelSource ? <> (set by {event.logLevelSource})</> : null}</>
            : <NotRecorded>not recorded (filters read an absent level as info)</NotRecorded>}
        </Field>
        {event.statusMessage && <Field label="Status message" source="captured">{event.statusMessage}</Field>}
        <Field label="Error" source="captured">
          {event.error
            ? <><code className="font-mono">{event.error.type ?? 'error'}</code>{isWithheldText(event.error.message)
                ? <NotRecorded>: message withheld by the run&apos;s content policy</NotRecorded>
                : event.error.message ? `: ${event.error.message}` : ''}</>
            : <NotRecorded>{event.outcome === 'failed' ? 'no error detail recorded' : 'none recorded'}</NotRecorded>}
        </Field>
        {contentParts(event.stream, event.record).map(part => (
          <Field key={part.label} label={part.label} source="derived">
            {part.state === 'stored' ? part.text : <NotRecorded>{part.text}</NotRecorded>}
          </Field>
        ))}
        <Field label="Masked values" source="derived">
          {event.redactions.length > 0
            ? <>Masked at capture by rule{event.redactions.length === 1 ? '' : 's'}{' '}
                {event.redactions.map((r, i) => <span key={r}>{i > 0 ? ', ' : ''}<code className="font-mono">{r}</code></span>)}</>
            : <NotRecorded>no [REDACTED:…] marker in this record</NotRecorded>}
        </Field>
        {event.parentSpanId && (
          <Field label="Parent span" source="captured"><code className="font-mono">{event.parentSpanId}</code></Field>
        )}
        {event.agentCallId && (
          <Field label="Chosen by" source="derived">
            <RelatedButton id={event.agentCallId} notHeld={notHeld} byRecordId={byRecordId} onSelect={onSelect} />
          </Field>
        )}
        {event.logicalCallId && event.stream === 'transport' && (
          <Field label="Attempt of" source="derived">
            <RelatedButton id={event.logicalCallId} notHeld={notHeld} byRecordId={byRecordId} onSelect={onSelect} />
          </Field>
        )}
        {event.stream === 'model' && choiceIds.length > 0 && (
          <Field label="Tool calls" source="derived">
            <ul className="space-y-0.5">
              {choiceIds.map(id => (
                <li key={id}><RelatedButton id={id} notHeld={notHeld} byRecordId={byRecordId} onSelect={onSelect} /></li>
              ))}
            </ul>
          </Field>
        )}
        {onShowInTrace && (
          <Field label="In the trace" source="derived">
            {notDrawn
              ? <NotRecorded>{notDrawn}</NotRecorded>
              : (
                <button type="button" onClick={() => onShowInTrace(event.key)} className="text-[var(--color-accent)] hover:underline text-left">
                  Show in trace (Waterfall)
                </button>
              )}
          </Field>
        )}
      </dl>
      <p className="mt-2 text-[10px] text-[var(--color-text-faint)]">
        Related calls are joined on the ids the records carry (<code className="font-mono">agent_call_id</code>,{' '}
        <code className="font-mono">tool_choice_call_ids</code>, the logical call id); a join is not a claim that one call caused another.
      </p>
      <RawRecord record={event.record} />
    </section>
  );
}

export interface EventInspectorProps {
  capsule: FullCapsule;
  /** The `?event=` value; '' selects the first observed failure, else the first event. */
  selectedKey?: string;
  /** `browse`: one step of moving through the list with the keys; otherwise a choice. */
  onSelectKey?: (key: string, how?: 'browse') => void;
  /** Open the Integrity view (seal verification). */
  onOpenIntegrity?: () => void;
  /** #268 — open the Trace view's Waterfall on this event (the selection is shared). */
  onShowInTrace?: (key: string) => void;
  /** #268 — opened from the trace: focus the list and scroll the selection into view once. */
  focusOnMount?: boolean;
  onFocused?: () => void;
}

export default function EventInspector({
  capsule, selectedKey, onSelectKey, onOpenIntegrity, onShowInTrace, focusOnMount, onFocused,
}: EventInspectorProps) {
  const [localKey, setLocalKey] = useState('');
  const key = selectedKey ?? localKey;
  const [failuresOnly, setFailuresOnly] = useState(false);
  // `anchor` is the selection the window was last set for; null follows the selection.
  const [win, setWin] = useState<RowWindow & { anchor: string | null }>(
    { start: 0, end: EVENT_PAGE, anchor: null },
  );
  const [announcement, setAnnouncement] = useState('');
  const listRef = useRef<HTMLUListElement>(null);

  const model = runEventsFor(capsule);
  const { events } = model;
  const notLoaded = unloadedCalls(capsule);
  const partial = notLoaded > 0;
  const failures = useMemo(() => observedFailures(events), [events]);
  const firstFailure = failures[0] ?? null;
  const byKey = useMemo(() => new Map(events.map(ev => [ev.key, ev])), [events]);
  const byRecordId = useMemo(() => {
    const m = new Map<string, RunEvent>();
    for (const ev of events) if (ev.recordId && !m.has(ev.recordId) && ev.stream !== 'transport') m.set(ev.recordId, ev);
    return m;
  }, [events]);
  const failedCount = useMemo(() => events.filter(ev => ev.outcome === 'failed').length, [events]);
  const visible = useMemo(
    () => (failuresOnly ? events.filter(ev => ev.outcome === 'failed') : events),
    [events, failuresOnly],
  );

  const missing = key !== '' && !byKey.has(key);
  const selected: RunEvent | null = key === '' ? (firstFailure ?? events[0] ?? null) : (byKey.get(key) ?? null);
  const selIdx = selected ? visible.indexOf(selected) : -1;
  // The rows mounted now. A selection that changed from outside (a link, the
  // first render) is brought in; after "Show more"/"Show earlier" the window
  // stays where the user put it, even if the selection is no longer in it.
  const shown = win.anchor !== null && win.anchor === (selected?.key ?? '')
    ? clampWindow(win, visible.length, EVENT_WINDOW_MAX)
    : windowIncluding(win, selIdx, visible.length, EVENT_WINDOW_MAX);
  const selMounted = selIdx >= shown.start && selIdx < shown.end;
  const t0 = events.find(ev => ev.startedMs !== null)?.startedMs ?? null;

  const resetWindow = () => setWin({ start: 0, end: EVENT_PAGE, anchor: null });
  // A new run starts with the first page again.
  useEffect(() => {
    setWin({ start: 0, end: EVENT_PAGE, anchor: null });
    setFailuresOnly(false);
  }, [capsule.run_id]);

  function select(k: string, how?: 'browse') {
    const idx = visible.findIndex(ev => ev.key === k);
    setWin({ ...windowIncluding(shown, idx, visible.length, EVENT_WINDOW_MAX), anchor: k });
    if (!onSelectKey) setLocalKey(k);
    else if (how) onSelectKey(k, how);
    else onSelectKey(k);
  }

  function page(next: RowWindow, buttonGone: boolean) {
    setWin({ ...next, anchor: selected?.key ?? '' });
    // The button just used disappears when the window reaches that end of the
    // list; give focus to the list instead of letting it fall to the page.
    if (buttonGone) listRef.current?.focus();
  }

  function pageEarlier() {
    const next = showEarlier(shown, visible.length, EVENT_PAGE, EVENT_WINDOW_MAX);
    page(next, next.start === 0);
  }

  function pageLater() {
    const next = showLater(shown, visible.length, EVENT_PAGE, EVENT_WINDOW_MAX);
    page(next, next.end >= visible.length);
  }

  // Keep the keyboard selection in view (only after a key press: opening the
  // view must not scroll the page).
  const scrollPending = useRef(!!focusOnMount);
  useEffect(() => {
    if (!focusOnMount) return;
    listRef.current?.focus();
    onFocused?.();
    // Mount only: a plain URL load or view switch never takes focus.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (!selected || !scrollPending.current) return;
    scrollPending.current = false;
    const el = document.getElementById(optionId(selected.key));
    if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'nearest' });
  }, [selected]);

  function move(to: number) {
    if (visible.length === 0) return;
    const next = visible[Math.max(0, Math.min(visible.length - 1, to))];
    scrollPending.current = true;
    select(next.key, 'browse');
  }

  // One row down or up. When the filter hides the selection, the step is taken
  // from its place in the whole list, so it never jumps back to the start.
  function step(by: 1 | -1) {
    if (selIdx >= 0) return move(selIdx + by);
    if (!selected) return move(0);
    const from = events.indexOf(selected);
    const rest = by > 0 ? events.slice(from + 1) : events.slice(0, from).reverse();
    const listed = new Set(visible);
    const next = rest.find(ev => listed.has(ev));
    if (next) move(visible.indexOf(next));
  }

  function onListKey(e: ReactKeyboardEvent<HTMLUListElement>) {
    const modifier = e.metaKey || e.ctrlKey || e.altKey;
    const letter = !modifier && singleKeyShortcutsEnabled() && (e.key === 'j' || e.key === 'k');
    let handled = true;
    if (e.key === 'ArrowDown' || (letter && e.key === 'j')) step(1);
    else if (e.key === 'ArrowUp' || (letter && e.key === 'k')) step(-1);
    else if (e.key === 'Home') move(0);
    else if (e.key === 'End') move(visible.length - 1);
    else handled = false;
    if (handled) {
      e.preventDefault();
      // Keep j/k inside the list: the Runs view also binds them, to move the run selection.
      e.stopPropagation();
    }
  }

  // Stepping is relative to the selection's place in the whole list, so it also
  // works from an event that did not fail. No wrap-around.
  const at = selected ? events.indexOf(selected) : -1;
  const failureNo = selected ? failures.indexOf(selected) + 1 : 0;
  const previousFailure = failures.filter(ev => events.indexOf(ev) < at).at(-1) ?? null;
  const nextFailure = failures.find(ev => events.indexOf(ev) > at) ?? null;

  function goToFailure(ev: RunEvent | null, which: string) {
    if (!ev) return;
    scrollPending.current = true;
    select(ev.key);
    setAnnouncement(`Selected ${which}: ${STREAM_LABEL[ev.stream]} ${ev.label}.`);
    listRef.current?.focus();
  }

  const counts = {
    model: events.filter(ev => ev.stream === 'model').length,
    transport: events.filter(ev => ev.stream === 'transport').length,
    tool: events.filter(ev => ev.stream === 'tool').length,
  };

  return (
    <section aria-label="Run events" className="space-y-3">
      <header className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-3 space-y-2">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <div>
            <h3 className="text-xs font-medium text-[var(--color-text)]">Events</h3>
            <p className="text-[10px] text-[var(--color-text-faint)] font-mono mt-0.5" data-testid="event-counts">
              {partial && `${(events.length + notLoaded).toLocaleString('en-US')} events, of which loaded: `}
              {events.length} event{events.length === 1 ? '' : 's'}: {counts.model} model call{counts.model === 1 ? '' : 's'}
              {counts.transport > 0 && `, ${counts.transport} HTTP attempt${counts.transport === 1 ? '' : 's'}`}
              , {counts.tool} tool call{counts.tool === 1 ? '' : 's'} · {failedCount} failed
            </p>
          </div>
          <div className="flex items-center gap-1.5 flex-wrap">
            {firstFailure ? (
              <>
                <Button size="sm" variant="secondary" onClick={() => goToFailure(firstFailure, 'the first observed failure')}>
                  Jump to first failure
                </Button>
                {failures.length > 1 && (
                  <>
                    <Button size="sm" variant="ghost" disabled={!previousFailure} onClick={() => goToFailure(previousFailure, 'the previous failure')}>
                      Previous failure
                    </Button>
                    <Button size="sm" variant="ghost" disabled={!nextFailure} onClick={() => goToFailure(nextFailure, 'the next failure')}>
                      Next failure
                    </Button>
                    <span className="text-[10px] text-[var(--color-text-muted)] tabular-nums" data-testid="failure-position">
                      {failureNo > 0 ? `Failure ${failureNo} of ${failures.length}` : `${failures.length} failures`}
                    </span>
                  </>
                )}
              </>
            ) : (
              <span className="text-[10px] text-[var(--color-text-muted)]" data-testid="event-no-failure">
                {(() => { const t = firstFailureTarget(capsule); return t.kind === 'none' ? t.message : ''; })()}
              </span>
            )}
            <label className="inline-flex items-center gap-1 text-[10px] text-[var(--color-text-muted)]">
              <input type="checkbox" checked={failuresOnly} onChange={e => { setFailuresOnly(e.target.checked); resetWindow(); }} />
              Failed events only
            </label>
          </div>
        </div>
        <p className="text-[10px] text-[var(--color-text-muted)]">
          Read from the capsule as stored. This view does not check the seal
          {onOpenIntegrity
            ? <> — <button type="button" className="text-[var(--color-accent)] hover:underline" onClick={onOpenIntegrity}>verify it in Integrity</button>.</>
            : '.'}
          {' '}Order: recorded <code className="font-mono">started_at</code>.
        </p>
        {model.replay && (
          <p className="text-[10px] text-[var(--color-status-pending)]" data-testid="event-replay-note">
            This capsule is a {model.replay.mode ?? 'replay'} replay of run <code className="font-mono">{model.replay.of}</code>:
            its records were written while the replay ran, not by the original run.
          </p>
        )}
        {model.gaps.length > 0 && (
          <ul aria-label="Evidence gaps" className="list-disc pl-4 text-[10px] text-[var(--color-text-muted)] space-y-0.5">
            {model.gaps.map(g => <li key={g}>{g}</li>)}
          </ul>
        )}
        <details className="text-[10px] text-[var(--color-text-muted)]">
          <summary className="cursor-pointer text-[var(--color-text-faint)]">What the labels mean</summary>
          <ul className="mt-1 space-y-0.5 pl-1">
            {(Object.keys(PROVENANCE_LABEL) as Array<keyof typeof PROVENANCE_LABEL>).map(p => (
              <li key={p}><strong>{PROVENANCE_LABEL[p]}</strong> — {PROVENANCE_HELP[p]}</li>
            ))}
            <li><strong>captured / derived</strong> — a captured field is read verbatim from the record; a derived one (outcome,
              provenance, what the request and response fields hold, masked values, related calls, the time offset) is computed by this view from captured fields.</li>
            <li><strong>First observed failure</strong> — the earliest event by recorded start time whose recorded status is not
              <code className="font-mono"> success</code>. It is where the evidence first shows a failure, not a root cause.</li>
            <li>Keys: ↑/↓ or j/k move between events, Home/End jump to the ends.</li>
          </ul>
        </details>
      </header>

      <p className="sr-only" aria-live="polite">{announcement}</p>

      {missing && (
        <p role="status" className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-2 text-xs text-[var(--color-text-muted)]" data-testid="event-missing">
          Event <code className="font-mono">{key}</code> is {notHeldReason(capsule)}.{' '}
          {partial
            ? 'It may be in the part that is not loaded yet.'
            : 'The link may point to another run, or to a record this capsule does not hold.'} Pick an event below.
        </p>
      )}

      {events.length === 0 ? (
        <EmptyState
          variant="inline"
          message={
            capsule.capsule_available === false
              ? 'The capsule files are not on disk, so the events of this run cannot be listed.'
              : unreadCallLines(capsule) > 0
                ? 'No event of this run could be read: its call records are damaged.'
                : 'No model calls, HTTP attempts or tool calls were recorded for this run.'
          }
          hint="The Inspect view shows the manifest and the trace."
        />
      ) : (
        <div className="grid lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] gap-3 items-start">
          <div className="min-w-0 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)]">
            {shown.start > 0 && (
              <div className="flex items-center justify-between gap-2 px-2 py-1.5 border-b border-[var(--color-border)] text-[10px] text-[var(--color-text-muted)]">
                <span data-testid="event-window-above">
                  {shown.start.toLocaleString()} earlier event{shown.start === 1 ? '' : 's'} not shown
                </span>
                <Button size="sm" variant="ghost" onClick={pageEarlier}>
                  Show {Math.min(EVENT_PAGE, shown.start)} earlier
                </Button>
              </div>
            )}
            {visible.length === 0 ? (
              <p className="p-3 text-xs text-[var(--color-text-muted)]">No event recorded a non-success status.</p>
            ) : (
              <ul
                ref={listRef}
                id={EVENT_LIST_ID}
                role="listbox"
                aria-label="Run events in recorded order"
                tabIndex={0}
                aria-activedescendant={selected && selMounted ? optionId(selected.key) : undefined}
                onKeyDown={onListKey}
                className="max-h-[60vh] overflow-y-auto divide-y divide-[var(--color-border)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-accent)]"
              >
                {visible.slice(shown.start, shown.end).map((ev, i) => (
                  <li
                    key={ev.key}
                    id={optionId(ev.key)}
                    role="option"
                    aria-selected={selected?.key === ev.key}
                    aria-posinset={shown.start + i + 1}
                    aria-setsize={visible.length}
                    onClick={() => select(ev.key)}
                    className={clsx(
                      'flex max-lg:flex-wrap items-center gap-2 px-2 py-1.5 text-xs cursor-pointer min-w-0',
                      selected?.key === ev.key && QUIET_TEXT_ON_TINT,
                      selected?.key === ev.key
                        ? 'bg-[color-mix(in_oklab,var(--color-accent)_12%,transparent)]'
                        : 'hover:bg-[var(--color-surface-hover)]',
                    )}
                  >
                    <StatusPill status={ev.outcome === 'unknown' ? null : ev.outcome === 'ok' ? 'success' : 'failure'} variant="dot" />
                    <span className="shrink-0 w-16 font-mono text-[10px] text-[var(--color-text-faint)] tabular-nums">
                      {fmtOffset(ev.startedMs, t0)}
                    </span>
                    <span className="shrink-0 text-[10px] text-[var(--color-text-muted)]">{STREAM_LABEL[ev.stream]}</span>
                    <span className="truncate font-mono">{ev.label}</span>
                    <span className="sr-only">, {outcomeText(ev)}</span>
                    {firstFailure?.key === ev.key && (
                      <span className="shrink-0 text-[9px] uppercase tracking-wider text-[var(--color-status-failure)]">first failure</span>
                    )}
                    {ev.redactions.length > 0 && (
                      <span className="shrink-0 text-[9px] text-[var(--color-text-faint)]" title={`Masked: ${ev.redactions.join(', ')}`}>
                        masked
                      </span>
                    )}
                    {ev.contentNotStored && (
                      <span className="shrink-0 text-2xs text-[var(--color-text-faint)]" title="The record did not store all of this call's content; the detail says what and why">
                        content not stored
                      </span>
                    )}
                    <span className="ml-auto"><ProvenanceBadge event={ev} /></span>
                  </li>
                ))}
              </ul>
            )}
            {(shown.start > 0 || shown.end < visible.length) && (
              <div className="flex items-center justify-between gap-2 px-2 py-1.5 border-t border-[var(--color-border)] text-[10px] text-[var(--color-text-muted)]">
                <span data-testid="event-window">
                  {shown.start === 0
                    ? <>Showing {shown.end.toLocaleString()} of {visible.length.toLocaleString()} events</>
                    : <>Showing events {(shown.start + 1).toLocaleString()}–{shown.end.toLocaleString()} of {visible.length.toLocaleString()}</>}
                </span>
                {shown.end < visible.length && (
                  <Button size="sm" variant="ghost" onClick={pageLater}>
                    Show {Math.min(EVENT_PAGE, visible.length - shown.end)} more
                  </Button>
                )}
              </div>
            )}
            {visible.length > EVENT_WINDOW_MAX && (
              <p className="px-2 pb-1.5 text-[10px] text-[var(--color-text-muted)]" data-testid="event-window-cap">
                The list holds at most {EVENT_WINDOW_MAX.toLocaleString()} events at a time. <strong>Show earlier</strong> and{' '}
                <strong>Show more</strong> move it; the arrow keys, Home and End move it with the selection;{' '}
                <strong>Failed events only</strong> narrows it. Every record is in the capsule&apos;s{' '}
                <code className="font-mono">model-calls.jsonl</code> and <code className="font-mono">tool-calls.jsonl</code>.
              </p>
            )}
          </div>
          {selected
            ? (
              <EventDetail
                event={selected}
                notHeld={partial ? notHeldReason(capsule) : 'not in this capsule'}
                byRecordId={byRecordId}
                onSelect={k => select(k)}
                hasRootSpan={traceHasRootSpan(capsule.trace)}
                onShowInTrace={onShowInTrace}
              />
            )
            : <p className="text-xs text-[var(--color-text-muted)]">Select an event to see where it came from.</p>}
        </div>
      )}
    </section>
  );
}
