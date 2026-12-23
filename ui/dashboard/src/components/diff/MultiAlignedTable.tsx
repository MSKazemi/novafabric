import { Fragment, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  EARLIER_DIVERGENCE_NOTE,
  describeDivergence,
  describeRow,
  isIncomplete,
  mayHaveDivergedEarlier,
  type AlignedComparison,
  type AlignedRow,
  type StreamKey,
} from './alignedComparison';
import { VerdictBadge } from './AlignedDiffView';
import { WINDOW_ROWS } from './collapseRows';
import { alignRuns, rowDiffers, sharedIds, type MultiRow, type MultiStream } from './multiAlignment';
import RecordLink, { type OpenInvestigation } from './RecordLink';

export interface MultiRun {
  runId: string;
  /** Baseline → this run, as the server answered; null without an answer. */
  comparison: AlignedComparison | null;
  busy: boolean;
}

const STREAMS: ReadonlyArray<[StreamKey, string]> = [['model_calls', 'Model calls'], ['tool_calls', 'Tool calls']];
const CELL = 'border-t border-[var(--color-border)] px-2 py-1.5 align-top';
const HEAD = `${CELL} text-left font-medium`;
const BUTTON = 'rounded border border-[var(--color-border-strong)] px-2 py-1 text-[11px] font-medium text-[var(--color-text)] hover:bg-[var(--color-bg-sunken)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]';
const MUTED = 'text-[var(--color-text-muted)]';

/** What a column says while it has no answer: never a verdict. */
function unanswered(run: MultiRun): string {
  return run.busy ? 'comparing…' : 'no comparison';
}

function FirstMark() {
  return <span className="ml-1 text-[10px] font-semibold text-[var(--color-status-pending)]">First divergence</span>;
}

function Cell({ run, row }: { run: MultiRun; row: AlignedRow | null }) {
  if (!run.comparison) return <span className={MUTED}>{unanswered(run)}</span>;
  if (!row) return <span className={MUTED}>Not listed</span>;
  return (
    <>
      <VerdictBadge verdict={row.verdict} label={row.verdict === 'removed' ? 'Not in this run' : undefined} />
      {(row.verdict === 'changed' || row.verdict === 'not_compared') && (
        <span className={`ml-1 ${MUTED}`}>{describeRow(row)}</span>
      )}
      {row.isFirstDivergence && <FirstMark />}
    </>
  );
}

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
  const wanted = onlyDifferences ? listed.filter(([row]) => rowDiffers(row, comparisons)) : listed;
  const rest = wanted.slice(shown);
  const restDiffering = rest.filter(([row]) => rowDiffers(row, comparisons)).length;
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
          {runs.map((run, column) => <td key={run.runId} className={CELL}><Cell run={run} row={row.cells[column]} /></td>)}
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
          return (
            <td key={run.runId} className={CELL}>
              {!run.comparison ? <span className={MUTED}>{unanswered(run)}</span>
                : extra.length === 0 ? <span className={MUTED}>none</span>
                  : <>{extra.length} call{extra.length !== 1 ? 's' : ''}{extra.some(r => r.isFirstDivergence) && <FirstMark />}</>}
            </td>
          );
        })}
      </tr>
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
