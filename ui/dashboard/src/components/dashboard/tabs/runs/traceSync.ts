/**
 * Synchronized selection between the Events view and the Trace view's
 * waterfall (issue #268, second slice). Pure functions only.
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
import type { TraceRowEvent } from '../../../capsule/TraceWaterfall';
import { STREAM_LABEL, runEventsFor, type RunEvent, type RunEventsModel } from './eventModel';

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

/** Why the waterfall cannot show `event`, or null when it draws it. */
export function notDrawnReason(event: RunEvent, hasRootSpan: boolean): string | null {
  if (event.stream === 'transport') return NOT_DRAWN_TRANSPORT;
  if (!hasRootSpan) return NOT_DRAWN_NO_ROOT;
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
      notDrawn: `Event ${selectedKey} is not in this run's capsule.`,
    };
  }
  return {
    rows,
    selected,
    selectedParentSpanId: selected.parentSpanId,
    notDrawn: notDrawnReason(selected, traceHasRootSpan(capsule.trace)),
  };
}
