import { Fragment, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  EARLIER_DIVERGENCE_NOTE,
  describeDivergence,
  isIncomplete,
  mayHaveDivergedEarlier,
  type AlignedComparison,
  type StreamKey,
} from './alignedComparison';
import { WINDOW_ROWS } from './collapseRows';
import { addedCount, alignRuns, rowDiffers, sharedIds, type MultiRow, type MultiStream } from './multiAlignment';
import RecordLink, { type OpenInvestigation } from './RecordLink';
import { BUTTON, CELL, Cell, FirstMark, HEAD, MUTED, unanswered, type MultiRun } from './runCells';

const STREAMS: ReadonlyArray<[StreamKey, string]> = [['model_calls', 'Model calls'], ['tool_calls', 'Tool calls']];
/** A run's first divergence from the baseline, with links where an id names one call. */
function Divergence({ run, baseline, column, onOpen }: {
  run: MultiRun;
  baseline: string;
  column: number;
  onOpen?: OpenInvestigation;
}) {
  const c = run.comparison;
  if (!c) return <span className={MUTED}>{unanswered(run)}</span>;
  const fd = c.firstDivergence;
  if (fd.kind === 'none') return <>none in model or tool calls</>;
  if (fd.kind === 'not_derivable') return <>{`not derivable. ${fd.why}`}</>;
  const rows = c.rows[fd.detail.stream];
  const link = (side: 'idA' | 'idB', id: string | null, of: string, runId: string) => {
    if (id === null) return null;
    if (sharedIds(rows, side).has(id)) return <span className="font-mono">{id}</span>;
    return <span className="font-mono"><RecordLink side={of} runId={runId} stream={fd.detail.stream} recordId={id} onOpen={onOpen} /></span>;
  };
  return (
    <>
      <span className="block">{describeDivergence(fd.detail)}</span>
      <span className={`block break-all ${MUTED}`}>
        Baseline: {link('idA', fd.detail.recordIdA, '1', baseline) ?? 'no call'}
        {' · '}
        this run: {link('idB', fd.detail.recordIdB, String(column + 2), run.runId) ?? 'no call'}
      </span>
      {mayHaveDivergedEarlier(c) && <span className="block text-[var(--color-status-pending)]">{EARLIER_DIVERGENCE_NOTE}</span>}
    </>
  );
}

function StreamRows({ stream, title, data, runs, onlyDifferences, shown, onMore, onLast }: {
  stream: StreamKey;
  title: string;
  data: MultiStream;
  runs: MultiRun[];
  onlyDifferences: boolean;
  shown: number;
  onMore: () => void;
  /** The last "Show more" leaves with its row: focus needs somewhere to go. */
  onLast: () => void;
}) {
  const comparisons = runs.map(r => r.comparison);
  const listed: Array<[MultiRow, number]> = data.rows.map((row, i) => [row, i + 1]);
  const wanted = onlyDifferences ? listed.filter(([row]) => rowDiffers(row, comparisons, stream)) : listed;
  const rest = wanted.slice(shown);
  const restDiffering = rest.filter(([row]) => rowDiffers(row, comparisons, stream)).length;
  const noun = stream === 'model_calls' ? 'model call' : 'tool call';
  const columns = runs.length + 1;
  const note = (content: ReactNode) => <tr><td colSpan={columns} className={`${CELL} ${MUTED}`}>{content}</td></tr>;
  return (
    <tbody>
      <tr>
        <th scope="rowgroup" colSpan={columns} className={`${HEAD} uppercase tracking-wide text-[10px] ${MUTED}`}>{title}</th>
      </tr>
      {wanted.slice(0, shown).map(([row, position]) => (
        <tr key={row.id}>
          <th scope="row" className={HEAD}>
            <span className={MUTED}>#{position}</span>{' '}
            {row.toolName && <span className="font-mono">{row.toolName} </span>}
            <span className="font-mono break-all">{row.id}</span>
          </th>
          {runs.map((run, column) => <td key={run.runId} className={CELL}><Cell run={run} row={row.cells[column]} stream={stream} /></td>)}
        </tr>
      ))}
      {rest.length > 0 && note(
        <>
          <button type="button" onClick={() => { if (rest.length <= WINDOW_ROWS) onLast(); onMore(); }} className={BUTTON}>
            {`Show ${Math.min(WINDOW_ROWS, rest.length)} more ${noun} rows`}
          </button>
          <span className="ml-2">
            {`${rest.length} ${noun} row${rest.length !== 1 ? 's are' : ' is'} not drawn (${restDiffering} of them differ${restDiffering === 1 ? 's' : ''}).`}
          </span>
        </>,
      )}
      <tr>
        <th scope="row" className={`${HEAD} ${MUTED}`}>{`Only in this run: ${title.toLowerCase()}`}</th>
        {runs.map((run, column) => {
          const extra = data.added[column];
          const only = run.comparison ? addedCount(run.comparison, stream, extra) : 0;
          return (
            <td key={run.runId} className={CELL}>
              {!run.comparison ? <span className={MUTED}>{unanswered(run)}</span>
                : only === 0 ? <span className={MUTED}>none</span>
                  : <>{only} call{only !== 1 ? 's' : ''}{extra.some(r => r.isFirstDivergence) && <FirstMark />}</>}
            </td>
          );
        })}
      </tr>
      {comparisons.map((c, column) => c?.part != null && c.part[stream].differencesNotLoaded > 0 && (
        <Fragment key={`part ${runs[column].runId}`}>
          {note(`${title}, run ${column + 2}: ${c.part[stream].differencesNotLoaded.toLocaleString('en-US')} difference${c.part[stream].differencesNotLoaded === 1 ? ' is' : 's are'} in calls that are not loaded, so not in this table.`)}
        </Fragment>
      ))}
      {data.unplaced.map(({ pairs, differing }, column) => pairs > 0 && (
        <Fragment key={runs[column].runId}>
          {note(`${title}, run ${column + 2}: ${pairs} pair${pairs !== 1 ? 's are' : ' is'} not in the table, because no record id names one baseline call (${differing} differ${differing === 1 ? 's' : ''} or ${differing === 1 ? 'was' : 'were'} not compared).`)}
        </Fragment>
      ))}
    </tbody>
  );
}

/**
 * Three to five runs side by side (issue #270): the baseline's calls as rows, one
 * column per other run. The fields of a call are read in the two-run view, which
 * each column opens.
 */
export default function MultiAlignedTable({ baseline, runs, onOpenPair, onOpenInvestigation }: {
  baseline: string;
  runs: MultiRun[];
  onOpenPair: (runId: string) => void;
  onOpenInvestigation?: OpenInvestigation;
}) {
  const [onlyDifferences, setOnlyDifferences] = useState(false);
  const [shown, setShown] = useState<Record<StreamKey, number>>({ model_calls: WINDOW_ROWS, tool_calls: WINDOW_ROWS });
  const streams = useMemo(() => {
    const comparisons = runs.map(r => r.comparison);
    return { model_calls: alignRuns('model_calls', comparisons), tool_calls: alignRuns('tool_calls', comparisons) };
  }, [runs]);
  const title = `Aligned comparison of ${runs.length + 1} runs`;
  const scroller = useRef<HTMLDivElement>(null);

  return (
    <section aria-label={title} className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-medium text-[var(--color-text)]">{title}</h2>
        <label className={`flex items-center gap-1.5 text-xs ${MUTED}`}>
          <input type="checkbox" checked={onlyDifferences} onChange={e => setOnlyDifferences(e.target.checked)} />
          Only rows that differ
        </label>
      </div>
      <p className="text-[11px] text-[var(--color-text-faint)]">
        Rows are the baseline&apos;s calls; each column compares one run with the baseline. Open a pair to read a call&apos;s fields.
      </p>
      {/* A wide table scrolls sideways, so the scroll area takes keyboard focus. */}
      <div ref={scroller} className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]" tabIndex={0} role="group" aria-label="Runs side by side">
        <table className="w-full border-collapse text-xs text-[var(--color-text)]">
          <thead>
            <tr>
              <th scope="col" className={HEAD}>
                Baseline call
                <code className="block font-mono text-[10px] break-all text-[var(--color-text-faint)]">{baseline}</code>
              </th>
              {runs.map((run, column) => (
                <th key={run.runId} scope="col" className={HEAD}>
                  Run {column + 2}
                  <code className="block font-mono text-[10px] break-all text-[var(--color-text-faint)]">{run.runId}</code>
                  {run.comparison && isIncomplete(run.comparison) && (
                    <span className="block text-[10px] text-[var(--color-status-failure)]">Incomplete comparison</span>
                  )}
                  {run.comparison && run.comparison.approximateStreams.length > 0 && (
                    <span className="block text-[10px] text-[var(--color-status-pending)]">Approximate alignment</span>
                  )}
                  <button type="button" className={`mt-1 ${BUTTON}`} aria-label={`Open pair: baseline and run ${column + 2}`} onClick={() => onOpenPair(run.runId)}>
                    Open pair
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            <tr>
              <th scope="row" className={HEAD}>First divergence</th>
              {runs.map((run, column) => (
                <td key={run.runId} className={CELL}>
                  <Divergence run={run} baseline={baseline} column={column} onOpen={onOpenInvestigation} />
                </td>
              ))}
            </tr>
          </tbody>
          {STREAMS.map(([stream, name]) => (
            <StreamRows
              key={stream}
              stream={stream}
              title={name}
              data={streams[stream]}
              runs={runs}
              onlyDifferences={onlyDifferences}
              shown={shown[stream]}
              onMore={() => setShown(s => ({ ...s, [stream]: s[stream] + WINDOW_ROWS }))}
              onLast={() => scroller.current?.focus({ preventScroll: true })}
            />
          ))}
        </table>
      </div>
    </section>
  );
}
