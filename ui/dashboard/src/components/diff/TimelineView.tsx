import { useId, useMemo, useState } from 'react';

import { classifyRunLookupError } from '../../lib/investigationContext';
import type { AlignedRow, StreamKey } from './alignedComparison';
import { WINDOW_ROWS } from './collapseRows';
import { addedCount, alignRuns, mayBeUnloaded, rowDiffers, type MultiStream } from './multiAlignment';
import type { StreamRecords } from './PairDetail';
import { BUTTON, CELL, Cell, FirstMark, HEAD, MUTED, unanswered, type MultiRun } from './runCells';
import { orderByStart, type TimedRow } from './timelineOrder';

const WORD: Record<StreamKey, string> = { model_calls: 'model call', tool_calls: 'tool call' };

const after = (ms: number) => (ms < 1000 ? `+${Math.round(ms)} ms` : `+${(ms / 1000).toFixed(1)} s`);

const ID_FIELD: Record<StreamKey, string> = { model_calls: 'model_call_id', tool_calls: 'tool_call_id' };

/** True when the baseline has records of the stream that are not loaded. */
const recordsMissing = (records: StreamRecords, stream: StreamKey) =>
  (records.page?.totals[stream] ?? 0) > records[stream].length;

/** The rows whose record is loaded: without its start time a call has no place in the order. */
function withRecord(stream: StreamKey, aligned: MultiStream, records: StreamRecords): MultiStream {
  if (!recordsMissing(records, stream)) return aligned;
  const ids = new Set(records[stream].map(r => (r as Record<string, unknown> | null)?.[ID_FIELD[stream]]));
  return { ...aligned, rows: aligned.rows.filter(row => ids.has(row.id)) };
}

/** Where one run first diverges, said in terms of the rows of this order. */
function divergenceLine(run: MultiRun, name: string, rows: TimedRow[], column: number): string {
  const c = run.comparison;
  if (!c) return `${name}: ${unanswered(run)}.`;
  const fd = c.firstDivergence;
  if (fd.kind === 'none') return `${name}: no divergence in model or tool calls.`;
  if (fd.kind === 'not_derivable') return `${name}: first divergence not derivable.`;
  const call = WORD[fd.detail.stream];
  if (fd.detail.reason === 'added') return `${name}: first divergence is a ${call} only ${name} has, so it has no row.`;
  if (fd.notLoaded) return `${name}: first divergence is a ${call} that is not loaded.`;
  const at = rows.findIndex(t => t.row.cells[column]?.isFirstDivergence);
  return at < 0
    ? `${name}: first divergence is a ${call} that is not in this order.`
    : `${name}: first divergence at row ${at + 1}, a ${call} ${fd.detail.reason}.`;
}

function Order({ runs, names, records }: { runs: MultiRun[]; names: string[]; records: StreamRecords }) {
  const [onlyDifferences, setOnlyDifferences] = useState(false);
  const [shown, setShown] = useState(WINDOW_ROWS);
  const { streams, rows, partial } = useMemo(() => {
    const comparisons = runs.map(r => r.comparison);
    const of = (stream: StreamKey) => withRecord(stream, alignRuns(stream, comparisons), records);
    const streams = { model_calls: of('model_calls'), tool_calls: of('tool_calls') };
    const partial = (['model_calls', 'tool_calls'] as const)
      .some(stream => recordsMissing(records, stream) || comparisons.some(c => mayBeUnloaded(c, stream)));
    return { streams, rows: orderByStart(streams, records), partial };
  }, [runs, records]);

  if (!rows) {
    return <p className={`text-xs ${MUTED}`}>Some baseline call has no start time, so no order across model and tool calls is recorded.</p>;
  }
  const comparisons = runs.map(r => r.comparison);
  const numbered = rows.map((t, i) => [t, i + 1] as const);
  const wanted = onlyDifferences ? numbered.filter(([t]) => rowDiffers(t.row, comparisons, t.stream)) : numbered;
  const rest = wanted.length - Math.min(shown, wanted.length);
  const added: AlignedRow[][] = runs.map((_, column) => [...streams.model_calls.added[column], ...streams.tool_calls.added[column]]);
  const addedTotal = runs.map(({ comparison: c }, column) => (c
    ? addedCount(c, 'model_calls', streams.model_calls.added[column]) + addedCount(c, 'tool_calls', streams.tool_calls.added[column]) : 0));
  const columns = runs.length + 2;

  return (
    <>
      {partial && (
        <p className="text-xs text-[var(--color-status-pending)]" data-testid="timeline-part">
          {`Only part of the calls is loaded: ${rows.length} are placed here, and calls that are not loaded may belong between them.`}
        </p>
      )}
      <ul className="space-y-0.5 text-xs text-[var(--color-text)]">
        {runs.map((run, column) => <li key={run.runId}>{divergenceLine(run, names[column], rows, column)}</li>)}
      </ul>
      {runs.map((run, column) => {
        const pairs = streams.model_calls.unplaced[column].pairs + streams.tool_calls.unplaced[column].pairs;
        return pairs > 0 && (
          <p key={run.runId} className={`text-xs ${MUTED}`}>
            {`${names[column]}: ${pairs} pair${pairs !== 1 ? 's are' : ' is'} not in this order, because no record id names one baseline call.`}
          </p>
        );
      })}
      <label className={`flex items-center gap-1.5 text-xs ${MUTED}`}>
        <input type="checkbox" checked={onlyDifferences} onChange={e => setOnlyDifferences(e.target.checked)} />
        Only calls that differ
      </label>
      <div className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]" tabIndex={0} role="group" aria-label="Time order table">
        <table className="w-full border-collapse text-xs text-[var(--color-text)]">
          <thead>
            <tr>
              <th scope="col" className={HEAD}>After first</th>
              <th scope="col" className={HEAD}>Baseline call</th>
              {runs.map((run, column) => (
                <th key={run.runId} scope="col" className={HEAD}>{names[column]}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {wanted.slice(0, shown).map(([{ stream, row, offset }, position]) => (
              <tr key={`${stream} ${row.id}`} className={row.cells.some(c => c?.isFirstDivergence) ? 'bg-[color-mix(in_oklab,var(--color-status-pending)_8%,transparent)]' : undefined}>
                <td className={`${CELL} font-mono whitespace-nowrap ${MUTED}`}>{after(offset)}</td>
                <th scope="row" className={HEAD}>
                  <span className={MUTED}>{WORD[stream]} #{position}</span>{' '}
                  {row.toolName && <span className="font-mono">{row.toolName} </span>}
                  <span className="font-mono break-all">{row.id}</span>
                </th>
                {runs.map((run, column) => <td key={run.runId} className={CELL}><Cell run={run} row={row.cells[column]} stream={stream} /></td>)}
              </tr>
            ))}
            {rest > 0 && (
              <tr>
                <td colSpan={columns} className={`${CELL} ${MUTED}`}>
                  <button type="button" onClick={() => setShown(n => n + WINDOW_ROWS)} className={BUTTON}>
                    {`Show ${Math.min(WINDOW_ROWS, rest)} more rows`}
                  </button>
                  <span className="ml-2">{`${rest} row${rest !== 1 ? 's are' : ' is'} not drawn.`}</span>
                </td>
              </tr>
            )}
            <tr>
              <th scope="row" colSpan={2} className={`${HEAD} ${MUTED}`}>Only in another run (not placed)</th>
              {runs.map((run, column) => (
                <td key={run.runId} className={CELL}>
                  {!run.comparison ? <span className={MUTED}>{unanswered(run)}</span>
                    : addedTotal[column] === 0 ? <span className={MUTED}>none</span>
                      : <>{addedTotal[column]} call{addedTotal[column] !== 1 ? 's' : ''}{added[column].some(r => r.isFirstDivergence) && <FirstMark />}</>}
                </td>
              ))}
            </tr>
          </tbody>
        </table>
      </div>
    </>
  );
}

/**
 * Model and tool calls in one time order, which the per-stream tables cannot
 * show. Records the page does not hold yet are loaded only when it is asked for.
 */
export default function TimelineView({ baseline, runs, names, records }: {
  baseline: string;
  runs: MultiRun[];
  /** Column headings, in the order of `runs`. */
  names: string[];
  /** The baseline's records, with their start times, or how to load them. */
  records: StreamRecords | (() => Promise<StreamRecords>);
}) {
  const [open, setOpen] = useState(false);
  const [loaded, setLoaded] = useState<StreamRecords | null>(null);
  const [error, setError] = useState<string | null>(null);
  const id = useId();
  const held = typeof records === 'function' ? loaded : records;

  const toggle = () => {
    setOpen(o => !o);
    if (open || loaded || typeof records !== 'function') return;
    setError(null);
    records().then(setLoaded, (e: unknown) => setError(classifyRunLookupError(e).detail));
  };

  return (
    <div className="space-y-2">
      <button type="button" className={BUTTON} aria-expanded={open} aria-controls={open ? id : undefined} onClick={toggle}>
        {open ? 'Hide calls in time order' : 'Show calls in time order'}
      </button>
      {open && (
        <section id={id} aria-label="Calls in time order" className="space-y-2 rounded border border-[var(--color-border)] p-3">
          <p className="text-[11px] text-[var(--color-text-faint)]">
            Model and tool calls of the baseline <code className="font-mono break-all">{baseline}</code>, by when it started them. Calls only another run has are counted, not placed: the clocks of two runs are not compared.
          </p>
          {error !== null ? <p role="alert" className="text-xs text-[var(--color-status-failure)]">The baseline’s records could not be loaded: {error}</p>
            : held ? <Order runs={runs} names={names} records={held} />
              : <p role="status" className={`text-xs ${MUTED}`}>Loading the baseline’s records…</p>}
        </section>
      )}
    </div>
  );
}
