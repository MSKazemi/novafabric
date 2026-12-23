/**
 * The baseline's model and tool calls in one time order (issue #270). The diff
 * answer aligns each stream on its own and carries no times, so the order comes
 * from the baseline's records, by `started_at`, as the engine counts its steps.
 * Only the baseline's calls are ordered: two runs' clocks say nothing about each
 * other.
 */
import type { StreamKey } from './alignedComparison';
import type { MultiRow, MultiStream } from './multiAlignment';
import type { StreamRecords } from './PairDetail';

/** Whole seconds in ms, then the fraction in ns: `Date` alone drops microseconds. */
type Instant = [number, number];

export interface TimedRow {
  stream: StreamKey;
  row: MultiRow;
  /** Milliseconds after the first call of this order. */
  offset: number;
}

const STAMP = /^(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d(?::\d\d)?)(?:\.(\d+))?(Z|[+-]\d\d(?::?\d\d)?)?$/;
const ID_FIELD: Record<StreamKey, string> = { model_calls: 'model_call_id', tool_calls: 'tool_call_id' };
/** The engine's tie order: model calls before tool calls. */
const STREAMS: StreamKey[] = ['model_calls', 'tool_calls'];

/** A recorded start time; one without a zone is read as UTC, as the engine reads it. */
function instant(value: unknown): Instant | null {
  const m = typeof value === 'string' ? STAMP.exec(value) : null;
  if (!m) return null;
  const [, day, time, fraction = '', zone = 'Z'] = m;
  const offset = zone === 'Z' ? 'Z' : `${zone.slice(0, 3)}:${zone.slice(3).replace(':', '') || '00'}`;
  const ms = Date.parse(`${day}T${time}${offset}`);
  return Number.isNaN(ms) ? null : [ms, Number(fraction.padEnd(9, '0').slice(0, 9))];
}

/** The rows in time order, or null when some row's call has no readable start time. */
export function orderByStart(streams: Record<StreamKey, MultiStream>, records: StreamRecords): TimedRow[] | null {
  const timed: Array<{ stream: StreamKey; row: MultiRow; at: Instant; order: number; position: number }> = [];
  for (const [order, stream] of STREAMS.entries()) {
    const found = new Map<unknown, { at: Instant | null; position: number }>();
    records[stream].forEach((record, position) => {
      const r = record as Record<string, unknown> | null;
      const id = r?.[ID_FIELD[stream]];
      // An id two records carry names neither.
      found.set(id, { at: found.has(id) ? null : instant(r?.started_at), position });
    });
    for (const row of streams[stream].rows) {
      const hit = found.get(row.id);
      if (!hit?.at) return null;
      timed.push({ stream, row, at: hit.at, order, position: hit.position });
    }
  }
  timed.sort((a, b) => a.at[0] - b.at[0] || a.at[1] - b.at[1] || a.order - b.order || a.position - b.position);
  const first = timed[0]?.at;
  return timed.map(({ stream, row, at }) => ({ stream, row, offset: at[0] - first[0] + (at[1] - first[1]) / 1e6 }));
}
