/**
 * Synchronized selection between the Events view and the Trace view's
 * waterfall (issue #268, second slice), its Thread and Swimlane tabs and the
 * "Jump to first failure" control (third slice). Pure functions only.
 *
 * Both views share one selection: the `?event=` key the Events view already
 * uses (`<stream>:<record id>`). The waterfall draws model and tool calls from
 * the same record objects `GET /api/runs/{id}` returned, so a row is matched
 * to its event by record identity, not by re-deriving the key. That keeps the
 * duplicate-id (`~n`) and missing-id (`#index`) keys of the event model exact.
 *
 * What the waterfall does not draw is said, not hidden: HTTP transport
 * attempts are not drawn (they are evidence inside an SDK call, not calls of
 * their own), and with no root span the waterfall draws nothing at all.
 */
import type { FullCapsule } from '../../../../lib/api';
import type { FirstFailureTarget, TraceRowEvent } from '../../../capsule/TraceWaterfall';
import { unloadedLists } from './runPages';
import {
  STREAM_LABEL, firstObservedFailure, notHeldReason, runEventsFor, unreadCallsCaveat, type RunEvent, type RunEventsModel,
} from './eventModel';

const ROWS_CACHE = new WeakMap<RunEventsModel, Map<object, TraceRowEvent>>();

/** Record object → its event (key, outcome, label), for the model and tool calls the waterfall draws. */
export function traceRowEvents(model: RunEventsModel): Map<object, TraceRowEvent> {
  let rows = ROWS_CACHE.get(model);
  if (!rows) {
    rows = new Map();
    for (const ev of model.events) {
      if (ev.stream === 'transport') continue;
      rows.set(ev.record, {
        key: ev.key,
        outcome: ev.outcome,
        label: `${STREAM_LABEL[ev.stream]} ${ev.label}`,
      });
    }
    ROWS_CACHE.set(model, rows);
  }
  return rows;
}

/** True when the waterfall has a root span to draw calls under (a span without `parent_span_id`). */
export function traceHasRootSpan(trace: readonly unknown[] | null | undefined): boolean {
  return (trace ?? []).some(
    s => !!s && typeof s === 'object' && !(s as Record<string, unknown>).parent_span_id,
  );
}

export const NOT_DRAWN_TRANSPORT =
  'HTTP attempts are not drawn in the trace: they are evidence inside an SDK call, not calls of their own.';
export const NOT_DRAWN_NO_ROOT =
  'This capsule has no root trace span, so the waterfall draws no calls.';
export const NOT_DRAWN_ROOT_NOT_LOADED =
  'The root trace span is not among the spans loaded so far, so the waterfall draws no calls yet.';

/** Why the waterfall cannot show `event`, or null when it draws it. */
export function notDrawnReason(event: RunEvent, hasRootSpan: boolean, spansNotLoaded = false): string | null {
  if (event.stream === 'transport') return NOT_DRAWN_TRANSPORT;
  if (!hasRootSpan) return spansNotLoaded ? NOT_DRAWN_ROOT_NOT_LOADED : NOT_DRAWN_NO_ROOT;
  return null;
}

export interface TraceSelectionState {
  rows: Map<object, TraceRowEvent>;
  /** The selected event, or null when nothing is selected or the key is unknown. */
  selected: RunEvent | null;
  /** The selected event's recorded `parent_span_id`, to mark that span. */
  selectedParentSpanId: string | null;
  /** Shown (and announced) when a selected key has no waterfall row. */
  notDrawn: string | null;
}

/**
 * The waterfall's view of the shared `?event=` selection. `''` means no
 * explicit selection: the trace highlights nothing (the Events view's
 * default-to-first-failure is not carried over, so nothing is implied).
 */
export function traceSelection(capsule: FullCapsule, selectedKey: string): TraceSelectionState {
  const model = runEventsFor(capsule);
  const rows = traceRowEvents(model);
  if (!selectedKey) return { rows, selected: null, selectedParentSpanId: null, notDrawn: null };
  const selected = model.events.find(ev => ev.key === selectedKey) ?? null;
  if (!selected) {
    return {
      rows, selected: null, selectedParentSpanId: null,
      notDrawn: `Event ${selectedKey} is ${notHeldReason(capsule)}.`,
    };
  }
  return {
    rows,
    selected,
    selectedParentSpanId: selected.parentSpanId,
    notDrawn: notDrawnReason(
      selected, traceHasRootSpan(capsule.trace), unloadedLists(capsule).some(l => l.list === 'trace'),
    ),
  };
}

/**
 * Why the Thread and Swimlane tabs cannot show the selection. They draw every
 * model and tool call whether or not the trace has a root span, so only "not
 * in this capsule" and "an HTTP attempt" apply.
 */
export function callViewsNotDrawn(state: TraceSelectionState): string | null {
  return state.notDrawn === NOT_DRAWN_NO_ROOT || state.notDrawn === NOT_DRAWN_ROOT_NOT_LOADED ? null : state.notDrawn;
}

/**
 * Said when no recorded call failed. Scoped to the calls on purpose: the run
 * itself may still have failed (non-zero exit, killed, incomplete capture).
 */
export const NO_FAILED_EVENTS = 'No recorded model or tool call failed.';

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/**
 * The target of "Jump to first failure": the first observed failure of the
 * event model (the earliest event by recorded `started_at` whose recorded
 * `status` is not `success`, so `error`, `timeout`, `denied` or `partial`;
 * an HTTP attempt inside an SDK call is not the run's failure). With none,
 * the message says so plainly and names what was not counted.
 */
export function firstFailureTarget(capsule: FullCapsule): FirstFailureTarget {
  const { events } = runEventsFor(capsule);
  const first = firstObservedFailure(events);
  if (first) return { kind: 'found', key: first.key, label: `${STREAM_LABEL[first.stream]} ${first.label}` };
  const unread = unreadCallsCaveat(capsule);
  if (events.length === 0 && unread !== null) {
    return { kind: 'none', message: `No model or tool call could be read from this run. ${unread}` };
  }
  if (events.length === 0) {
    return {
      kind: 'none',
      message: capsule.capsule_available === false
        ? 'The capsule files are not on disk, so no event can be checked for a failure.'
        : 'No model or tool calls are recorded for this run, so there is no failed event to select.',
    };
  }
  const notes = [NO_FAILED_EVENTS];
  // Every failed event left is an HTTP attempt inside an SDK call (firstObservedFailure skips those).
  const attempts = events.filter(ev => ev.outcome === 'failed').length;
  if (attempts > 0) {
    notes.push(`${plural(attempts, 'HTTP attempt', 'HTTP attempts')} inside an SDK call failed; `
      + 'the SDK call records its own outcome.');
  }
  const unknown = events.filter(ev => ev.outcome === 'unknown').length;
  if (unknown > 0) {
    notes.push(`${plural(unknown, 'event has', 'events have')} no recorded status.`);
  }
  if (unread !== null) notes.push(unread);
  return { kind: 'none', message: notes.join(' ') };
}
