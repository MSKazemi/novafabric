import { Fragment, useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from 'react';
import { clsx } from 'clsx';

import { singleKeyShortcutsEnabled } from '../../lib/shortcuts';
import {
  announceDivergence,
  approximateNotice,
  buildAlignedComparison,
  describeDivergence,
  describePart,
  describeRow,
  describeTimeline,
  cliRef,
  diffCliCommand,
  EARLIER_DIVERGENCE_NOTE,
  differenceKeys,
  differencesNotLoaded,
  isIncomplete,
  isPart,
  mayHaveDivergedEarlier,
  notComparedNotice,
  notComparedRows,
  verdictLabel,
  type AlignedComparison,
  type AlignedRow,
  type StreamKey,
  type StreamPart,
  type Verdict,
} from './alignedComparison';
import { REVEAL_CHUNK, WINDOW_ROWS, collapseUnchanged, tallyItems, windowStartFor, type WindowItem } from './collapseRows';
import InvestigationLinks from '../dashboard/InvestigationLinks';
import PartNotice, { BOUNDARY_BUTTON } from '../ui/PartNotice';
import PairDetail, { type StreamRecords } from './PairDetail';
import RecordLink, { type OpenInvestigation } from './RecordLink';
import TimelineView from './TimelineView';
import { VerdictBadge } from './VerdictBadge';
import EmptyState from '../ui/EmptyState';

/**
 * Aligned A/B comparison (issue #270, first slice): the server's model-call and
 * tool-call pairs in alignment order, the first divergent step highlighted and
 * scrolled to, every verdict in words, and the equivalent `nova diff` command.
 * Second slice: step through the differing pairs with Previous/Next buttons, or
 * with ↓/↑ (and j/k) once focus is on a differing row; each step is announced.
 * Third slice: the selected differing pair (the first divergence on load) opens
 * a field-by-field comparison of its two records beneath its row, with each
 * record as readable JSON on request (`PairDetail`); the first divergence is
 * announced when a comparison loads.
 * Fourth slice: a long run of unchanged pairs collapses into one row with a button
 * that reveals a bounded chunk (`collapseRows.ts`); differing pairs are never folded.
 * Fifth slice: each table draws at most `WINDOW_ROWS` rows. Rows outside the
 * window are counted in a row above or below it, the table declares its full
 * size (`aria-rowcount`), and every differing pair stays reachable: Previous/Next
 * and the arrow keys move the window to the pair they go to.
 *
 * A very long comparison arrives in pages. The view says how much of it is shown
 * and how many differences are not; the next page is read only on request.
 *
 * Read-only. The table is content-free: record ids, the engine's verdict flags
 * and tool names. Record content appears only in a pair's detail, and only
 * after the user opens a record there. A pair whose content the server could not
 * compare is listed as such (never folded or called unchanged) and has its own
 * step button.
 *
 * A record id links to that run's event, and each run to its own views. Only the
 * selected row's links are in the Tab order, so a long table stays passable.
 */

const STREAM_TITLE: Record<StreamKey, string> = { model_calls: 'Model calls', tool_calls: 'Tool calls' };
const STREAMS: StreamKey[] = ['model_calls', 'tool_calls'];

/** The items of one stream in list order: every differing pair, or also the unchanged ones and their gaps. */
function streamItems(rows: AlignedRow[], onlyDifferences: boolean, revealed: Record<string, number>): WindowItem[] {
  return onlyDifferences
    ? rows.filter(r => r.verdict !== 'unchanged').map(row => ({ kind: 'row' as const, row }))
    : collapseUnchanged(rows, revealed);
}

const itemIndex = (items: WindowItem[], key: string) => items.findIndex(i => i.kind === 'row' && i.row.key === key);

/** The row that stands for the pairs above or below the window, with the button that draws them. */
function BoundaryRow({ side, items, columns, rowIndex, onShow }: {
  side: 'earlier' | 'later';
  /** The items outside the window on this side. */
  items: WindowItem[];
  columns: number;
  rowIndex: number;
  onShow: () => void;
}) {
  const { pairs, differing, notCompared } = tallyItems(items);
  return (
    <tr data-boundary={side} aria-rowindex={rowIndex}>
      <td colSpan={columns} className="border-t border-[var(--color-border)] py-1.5 text-[var(--color-text-muted)]">
        <button type="button" onClick={onShow} className={BOUNDARY_BUTTON}>
          {`Show ${Math.min(WINDOW_ROWS, items.length)} ${side} rows`}
        </button>
        <span className="ml-2 text-[11px]">
          {`${pairs} ${side} row${pairs !== 1 ? 's are' : ' is'} not drawn here (${differing} of them differ${differing === 1 ? 's' : ''}${notCompared > 0 ? `, ${notCompared} not compared` : ''}).`}
        </span>
      </td>
    </tr>
  );
}

/** One side's record id of a row, as a link where one can be offered; null without an id. */
type RenderId = (row: AlignedRow, side: 'A' | 'B', tabIndex?: number) => ReactNode;

function RecordCell({ id, placeholder, status }: { id: ReactNode; placeholder: string | null; status?: string | null }) {
  if (id === null && placeholder === null) return <span className="text-[var(--color-text-faint)]">—</span>;
  return (
    <span className="font-mono break-all">
      {id ?? <span className="text-[var(--color-text-faint)]">no record id</span>}
      {status ? <span className="ml-1 text-[var(--color-text-faint)]">({status})</span> : null}
      {placeholder ? <span className="ml-1 text-[var(--color-text-faint)]">replay placeholder: {placeholder}</span> : null}
    </span>
  );
}

function StreamTable({
  stream, part, unknownNotLoaded, rows, items, start, onPage, tableRef, onlyDifferences, rowRef, domId, onRowKeyDown, currentKey, onRowClick, canExpand, expandedKey, renderDetail, onReveal, inconclusive, runsDiffer, activeKey, renderId,
}: {
  /** The row whose links are in the Tab order. */
  activeKey: string | null;
  renderId: RenderId;
  /** True when "no difference listed" does not mean this stream has none. */
  inconclusive: boolean;
  /** True when the runs differ somewhere, in this stream or not. */
  runsDiffer: boolean;
  stream: StreamKey;
  /** Set when `rows` are only the stream's first pairs. */
  part: StreamPart | null;
  /** Calls of either stream that are not loaded and whose content was not compared. */
  unknownNotLoaded: number;
  rows: AlignedRow[];
  /** What the table lists, and where its window of `WINDOW_ROWS` starts. */
  items: WindowItem[];
  start: number;
  onPage: (stream: StreamKey, start: number) => void;
  tableRef: (stream: StreamKey, el: HTMLTableElement | null) => void;
  onlyDifferences: boolean;
  rowRef: (key: string, el: HTMLTableRowElement | null) => void;
  domId: (key: string) => string;
  onRowKeyDown: (e: ReactKeyboardEvent<HTMLTableRowElement>, key: string) => void;
  /** The row the Previous/Next difference cursor is on, if any. */
  currentKey: string | null;
  onRowClick: (key: string) => void;
  /** True when a differing row can open a field detail (the records were given). */
  canExpand: boolean;
  /** The row whose field detail is open beneath it, if any. */
  expandedKey: string | null;
  renderDetail: (row: AlignedRow) => ReactNode;
  onReveal: (gapId: string) => void;
}) {
  const counts = useMemo(() => {
    const c: Record<Verdict, number> = { changed: 0, added: 0, removed: 0, unchanged: 0, not_compared: 0 };
    for (const r of rows) c[r.verdict] += 1;
    return c;
  }, [rows]);
  const earlier = useMemo(() => items.slice(0, start), [items, start]);
  const shown = useMemo(() => items.slice(start, start + WINDOW_ROWS), [items, start]);
  const later = useMemo(() => items.slice(start + WINDOW_ROWS), [items, start]);
  const columns = stream === 'tool_calls' ? 6 : 5;
  // Position of the next drawn row among all the table's rows, drawn or not.
  let position = tallyItems(earlier).pairs;
  // Rows of pairs that are not loaded are in the table's count too, as far as it is known.
  const differing = part ? part.changed + part.added + part.removed + counts.not_compared : rows.length - counts.unchanged;
  const total = onlyDifferences ? differing : part?.total ?? rows.length;
  return (
    // A size container: 100cqw below is the width in view, however wide the table is.
    <div className="overflow-x-auto [container-type:inline-size]">
      <table
        ref={el => tableRef(stream, el)}
        // Focus lands here when the button that held it leaves with its rows.
        tabIndex={-1}
        aria-rowcount={total + 1}
        // Below this width the record ids broke in the middle; the box above scrolls instead.
        className="w-full min-w-[34rem] text-xs border-collapse focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]"
      >
        <caption className="text-left text-sm font-medium text-[var(--color-text)] mb-1">
          {/* The table can be wider than a phone; its title stays in view. */}
          <span className="inline-block sticky left-0 max-w-[100cqw]">
          {STREAM_TITLE[stream]}
          <span className="ml-2 text-[11px] font-normal text-[var(--color-text-muted)]">
            {part
              ? `first ${part.loaded.toLocaleString('en-US')} of ${part.total.toLocaleString('en-US')} aligned pairs shown; in all of them ${part.changed} changed, ${part.added} added, ${part.removed} removed`
              : `${rows.length} aligned pair${rows.length !== 1 ? 's' : ''}: ${counts.changed} changed, ${counts.added} added, ${counts.removed} removed, ${counts.unchanged} unchanged`}
            {counts.not_compared > 0 ? `, ${counts.not_compared} ${part ? 'shown with ' : ''}content not compared` : ''}
            {onlyDifferences && counts.unchanged > 0 ? ` (unchanged pairs hidden)` : ''}
          </span>
          </span>
        </caption>
        <thead>
          <tr aria-rowindex={1} className="text-left text-[10px] uppercase tracking-wide text-[var(--color-text-faint)]">
            <th scope="col" className="py-1 pr-2 font-medium">Pair</th>
            <th scope="col" className="py-1 pr-2 font-medium">Change</th>
            {stream === 'tool_calls' && <th scope="col" className="py-1 pr-2 font-medium">Tool</th>}
            <th scope="col" className="py-1 pr-2 font-medium">What differs</th>
            <th scope="col" className="py-1 pr-2 font-medium">Run A record</th>
            <th scope="col" className="py-1 font-medium">Run B record</th>
          </tr>
        </thead>
        <tbody>
          {earlier.length > 0 && (
            <BoundaryRow side="earlier" items={earlier} columns={columns} rowIndex={2} onShow={() => onPage(stream, Math.max(0, start - WINDOW_ROWS))} />
          )}
          {items.length === 0 && (
            <tr>
              <td colSpan={stream === 'tool_calls' ? 6 : 5} className="py-2">
                <EmptyState variant="line" message={<>{rows.length === 0 ? `Neither run recorded ${stream === 'model_calls' ? 'a model call' : 'a tool call'}.` : part && part.differencesNotLoaded > 0 ? `No difference among the calls shown; ${part.differencesNotLoaded} in the calls that are not loaded.` : part && unknownNotLoaded > 0 ? 'No difference among the calls shown; some calls that are not loaded could not be compared.' : inconclusive ? 'No difference listed for this stream; the comparison is partial.' : runsDiffer ? 'Every call in this stream is unchanged.' : 'No differences in this stream.'}</>} />
                </td>
            </tr>
          )}
          {shown.map(item => {
            const rowIndex = position + 2;
            position += item.kind === 'gap' ? item.count : 1;
            if (item.kind === 'gap') {
              const next = Math.min(REVEAL_CHUNK, item.count);
              return (
                <tr key={item.id} data-gap={item.id} aria-rowindex={rowIndex}>
                  <td colSpan={stream === 'tool_calls' ? 6 : 5} className="border-t border-[var(--color-border)] py-1.5 text-[var(--color-text-muted)]">
                    <button
                      type="button"
                      onClick={() => onReveal(item.id)}
                      className="rounded border border-[var(--color-border-strong)] px-2.5 py-1 text-xs font-medium text-[var(--color-text)] hover:bg-[var(--color-bg-raised)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]"
                    >
                      {`Show ${next} of ${item.count} hidden unchanged pairs (#${item.from} to #${item.to})`}
                    </button>
                    <span className="ml-2 text-[11px]">Unchanged pairs the server found equal; hidden to keep a long trace fast.</span>
                  </td>
                </tr>
              );
            }
            const row = item.row;
            // Everything but an unchanged pair can be focused and opened.
            const selectable = row.verdict !== 'unchanged';
            const expanded = selectable && canExpand && expandedKey === row.key;
            const detail = expanded ? renderDetail(row) : null;
            return (
            <Fragment key={row.key}>
            <tr
              id={domId(row.key)}
              aria-rowindex={rowIndex}
              ref={el => rowRef(row.key, el)}
              // Selectable rows take programmatic focus (the step buttons, ↓/↑, j/k);
              // they stay out of the Tab order so a long diff is not a Tab trap.
              tabIndex={selectable ? -1 : undefined}
              onKeyDown={selectable ? e => onRowKeyDown(e, row.key) : undefined}
              // A click that ends a text selection (e.g. a record id to copy) is
              // not a toggle; Enter is unaffected.
              onClick={selectable ? () => { if (!window.getSelection()?.toString()) onRowClick(row.key); } : undefined}
              // A row of a plain table cannot carry `aria-expanded`: the open one says so in words.
              data-expanded={selectable && canExpand ? expanded : undefined}
              aria-current={row.isFirstDivergence ? 'step' : undefined}
              data-verdict={row.verdict}
              data-current-difference={currentKey === row.key ? 'true' : undefined}
              className={clsx(
                'border-t border-[var(--color-border)] align-top focus:outline-2 focus:outline-offset-[-2px] focus:outline-[var(--color-accent)]',
                selectable && 'cursor-pointer',
                row.isFirstDivergence && 'bg-[color-mix(in_oklab,var(--color-accent)_12%,transparent)]',
              )}
            >
              <td className="py-1.5 pr-2 font-mono text-[var(--color-text-muted)]">#{row.position}</td>
              <td className="py-1.5 pr-2">
                <div className="flex flex-wrap items-center gap-1">
                  <VerdictBadge verdict={row.verdict} />
                  {expanded && <span className="sr-only">Fields shown below.</span>}
                  {row.isFirstDivergence && (
                    <span className="rounded bg-[var(--color-accent)] px-1.5 py-px text-[10px] font-semibold text-[var(--color-accent-fg)] whitespace-nowrap">
                      First divergence
                    </span>
                  )}
                </div>
              </td>
              {stream === 'tool_calls' && <td className="py-1.5 pr-2 font-mono">{row.toolName ?? '—'}</td>}
              <td className="py-1.5 pr-2 text-[var(--color-text)]">{describeRow(row)}</td>
              <td className="py-1.5 pr-2"><RecordCell id={renderId(row, 'A', row.key === activeKey ? 0 : -1)} placeholder={row.placeholderA} status={stream === 'tool_calls' ? row.statusA : null} /></td>
              <td className="py-1.5"><RecordCell id={renderId(row, 'B', row.key === activeKey ? 0 : -1)} placeholder={row.placeholderB} status={stream === 'tool_calls' ? row.statusB : null} /></td>
            </tr>
            {detail !== null && (
              <tr data-detail-for={row.key}>
                <td colSpan={stream === 'tool_calls' ? 6 : 5} className="pb-2"><div className="sticky left-0 w-[100cqw]">{detail}</div></td>
              </tr>
            )}
            </Fragment>
            );
          })}
          {later.length > 0 && (
            <BoundaryRow side="later" items={later} columns={columns} rowIndex={position + 2} onShow={() => onPage(stream, start + WINDOW_ROWS)} />
          )}
        </tbody>
      </table>
    </div>
  );
}

function CopyCliCommand({ runA, runB }: { runA: string; runB: string }) {
  const [message, setMessage] = useState('');
  const command = diffCliCommand(runA, runB);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(command);
      setMessage('Command copied.');
    } catch {
      setMessage('Clipboard unavailable. Select the command text and copy it manually.');
    }
  };
  return (
    <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2">
      <p className="text-[11px] text-[var(--color-text-muted)]">
        Same comparison in a terminal (prints the same first divergence; add <code>--output-format json</code> for the report this view reads):
      </p>
      <div className="mt-1 flex flex-wrap items-center justify-between gap-2">
        <code className="select-all break-all font-mono text-xs text-[var(--color-text)]">{command}</code>
        <button
          type="button"
          aria-label={`Copy command: ${command}`}
          onClick={() => void copy()}
          className="rounded border border-[var(--color-border-strong)] px-2.5 py-1 text-xs font-medium text-[var(--color-text)] hover:bg-[var(--color-bg-raised)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]"
        >
          Copy command
        </button>
      </div>
      <p role="status" aria-live="polite" className="mt-1 text-[11px] text-[var(--color-text-muted)] min-h-[1em]">{message}</p>
    </div>
  );
}

function OverallVerdict({ c }: { c: AlignedComparison }) {
  if (c.skippedLines > 0) {
    return (
      <p className="text-sm text-[var(--color-status-pending)]">
        Partial comparison: {c.skippedLines} record line{c.skippedLines !== 1 ? 's' : ''} could not be read and took no part in it.
        {c.hasChanges ? ' The runs differ in the records that were read.' : ' No difference among the records that were read — that does not make the runs identical.'}
      </p>
    );
  }
  if (isIncomplete(c) && c.hasChanges) {
    return (
      <p className="text-sm text-[var(--color-status-pending)]">
        Partial comparison: the runs differ, and there may be differences that are not listed.
      </p>
    );
  }
  if (isIncomplete(c)) {
    return (
      <p className="text-sm text-[var(--color-status-pending)]">
        Partial comparison: {c.approximateStreams.length > 0 ? 'the alignment is approximate and listed no difference' : 'the server could not establish that the runs agree'} — that does not make the runs identical.
      </p>
    );
  }
  return c.hasChanges
    ? <p className="text-sm text-[var(--color-text)]">The runs differ.</p>
    : <p className="text-sm text-[var(--color-text)]">No differences: the server found no changed, added or removed entry in any section. Trace spans are not part of this comparison.</p>;
}

/** The record ids a stream's records carry exactly once. */
function uniqueIds(records: readonly unknown[] | undefined, stream: StreamKey): Set<string> {
  const field = stream === 'model_calls' ? 'model_call_id' : 'tool_call_id';
  const seen = new Set<string>();
  const shared = new Set<string>();
  for (const record of records ?? []) {
    const id = (record as Record<string, unknown> | null)?.[field];
    if (typeof id !== 'string') continue;
    if (seen.has(id)) shared.add(id);
    seen.add(id);
  }
  for (const id of shared) seen.delete(id);
  return seen;
}

function pairName(row: AlignedRow): string {
  return `${STREAM_TITLE[row.stream]} pair #${row.position}`;
}

export default function AlignedDiffView({
  raw, comparisonKey, runA, runB, recordsA, recordsB, onOpenInvestigation, more,
}: {
  raw: unknown;
  /**
   * Stays the same while `raw` only gains pages of one comparison, so that what
   * the reader opened and selected is kept. Left out, every `raw` starts over.
   */
  comparisonKey?: unknown;
  runA?: string;
  runB?: string;
  /**
   * Each run's records (the capsule from `GET /api/runs/{id}`): given, a
   * selected differing pair opens its field detail. Null means that run's
   * capsule could not be loaded; leaving both out turns the detail off.
   */
  recordsA?: StreamRecords | null;
  recordsB?: StreamRecords | null;
  /** In-app navigation for the run and event links; without it they load the page. */
  onOpenInvestigation?: OpenInvestigation;
  /** How to load the next page of a comparison that is shown in part. */
  more?: { load: () => void; loading: boolean; error: string | null };
}) {
  const comparison = useMemo(() => buildAlignedComparison(raw, { runA, runB }), [raw, runA, runB]);
  const [onlyDifferences, setOnlyDifferences] = useState(false);
  const rowEls = useRef(new Map<string, HTMLTableRowElement>());
  const prefix = useId();
  const headingId = `${prefix}-heading`;
  const domId = useCallback((key: string) => `${prefix}-row-${key}`, [prefix]);
  const rowRef = useCallback((key: string, el: HTMLTableRowElement | null) => {
    if (el) rowEls.current.set(key, el); else rowEls.current.delete(key);
  }, []);

  const { part } = comparison;
  const unloaded = differencesNotLoaded(comparison);
  const identity = comparisonKey ?? comparison;

  const fd = comparison.firstDivergence;
  const targetKey = fd.kind === 'found' ? fd.rowKey : null;

  // Previous/Next difference: a place among the differing rows (display order),
  // -1 before the first step. A new comparison starts over. The row is what is
  // kept: a page of model calls comes in before the tool calls already listed.
  const timelineRuns = useMemo(() => [{ runId: comparison.runB, comparison, busy: false }], [comparison]);
  const diffKeys = useMemo(() => differenceKeys(comparison), [comparison]);
  const rowsByKey = useMemo(
    () => new Map([...comparison.rows.model_calls, ...comparison.rows.tool_calls].map(r => [r.key, r] as const)),
    [comparison],
  );
  const [cursorKey, setCursorKey] = useState<string | null>(null);
  const cursor = useMemo(() => (cursorKey === null ? -1 : diffKeys.indexOf(cursorKey)), [diffKeys, cursorKey]);
  // Pairs whose content was not compared are stepped through apart from the differences.
  const uncompared = useMemo(() => notComparedRows(comparison), [comparison]);
  const unknownKeys = useMemo(() => uncompared.filter(r => r.verdict === 'not_compared').map(r => r.key), [uncompared]);
  const [unknownKey, setUnknownKey] = useState<string | null>(null);
  const unknownCursor = unknownKey === null ? -1 : unknownKeys.indexOf(unknownKey);
  // Opened parts of long unchanged runs, per stream-scoped gap id; a new comparison starts closed.
  const [revealed, setRevealed] = useState<Record<string, number>>({});
  const items = useMemo(() => ({
    model_calls: streamItems(comparison.rows.model_calls, onlyDifferences, revealed),
    tool_calls: streamItems(comparison.rows.tool_calls, onlyDifferences, revealed),
  }), [comparison, onlyDifferences, revealed]);
  // Where each table's window starts. Until the user moves it, it holds the
  // first divergence (or starts at the top).
  const openingStarts = useMemo(() => {
    const at = (stream: StreamKey) => {
      if (!targetKey) return 0;
      const all = streamItems(comparison.rows[stream], onlyDifferences, {});
      const i = itemIndex(all, targetKey);
      return i < 0 ? 0 : windowStartFor(0, i, all.length, WINDOW_ROWS);
    };
    return { model_calls: at('model_calls'), tool_calls: at('tool_calls') };
  // A further page moves no window: the reader is where the button was.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [identity, onlyDifferences]);
  const [moved, setMoved] = useState<{ of: unknown; starts: Record<StreamKey, number> } | null>(null);
  const starts = useMemo(() => {
    const wanted = moved?.of === identity ? moved.starts : openingStarts;
    // Unchanged pairs at the end of a page can fold into one line with the next page's.
    const within = (stream: StreamKey) => Math.min(wanted[stream], Math.max(0, items[stream].length - 1));
    return { model_calls: within('model_calls'), tool_calls: within('tool_calls') };
  }, [moved, identity, openingStarts, items]);
  const setStart = useCallback((stream: StreamKey, start: number) => {
    setMoved({ of: identity, starts: { ...starts, [stream]: start } });
  }, [identity, starts]);

  const tableEls = useRef(new Map<StreamKey, HTMLTableElement>());
  const tableRef = useCallback((stream: StreamKey, el: HTMLTableElement | null) => {
    if (el) tableEls.current.set(stream, el); else tableEls.current.delete(stream);
  }, []);
  // A row asked for before the window holding it is drawn, and the table whose
  // rows were just swapped: both are dealt with once React has drawn them.
  const pendingRow = useRef<{ key: string; block: ScrollLogicalPosition } | null>(null);
  const swappedTable = useRef<StreamKey | null>(null);

  const focusRow = useCallback((el: HTMLTableRowElement, block: ScrollLogicalPosition) => {
    if (typeof el.scrollIntoView === 'function') el.scrollIntoView({ block });
    el.focus({ preventScroll: true });
  }, []);
  /** Move the window to the row if need be, then scroll to it and focus it. */
  const showRow = useCallback((key: string, block: ScrollLogicalPosition = 'nearest') => {
    const el = rowEls.current.get(key);
    if (el) {
      focusRow(el, block);
      return;
    }
    for (const stream of STREAMS) {
      const i = itemIndex(items[stream], key);
      if (i < 0) continue;
      pendingRow.current = { key, block };
      setStart(stream, windowStartFor(starts[stream], i, items[stream].length, WINDOW_ROWS));
    }
  }, [items, starts, setStart, focusRow]);
  useLayoutEffect(() => {
    const wanted = pendingRow.current;
    const el = wanted ? rowEls.current.get(wanted.key) : undefined;
    if (wanted && el) {
      pendingRow.current = null;
      focusRow(el, wanted.block);
    }
    const stream = swappedTable.current;
    if (stream) {
      swappedTable.current = null;
      if (document.activeElement === document.body) tableEls.current.get(stream)?.focus({ preventScroll: true });
    }
  });

  const onPage = useCallback((stream: StreamKey, start: number) => {
    swappedTable.current = stream;
    setStart(stream, start);
  }, [setStart]);
  const onReveal = useCallback((gapId: string) => {
    for (const stream of STREAMS) {
      const i = items[stream].findIndex(item => item.kind === 'gap' && item.id === gapId);
      if (i < 0) continue;
      swappedTable.current = stream;
      // Keep the pairs about to be revealed inside the window.
      if (i + REVEAL_CHUNK >= starts[stream] + WINDOW_ROWS) {
        setStart(stream, Math.max(0, i - (WINDOW_ROWS - REVEAL_CHUNK - 1)));
      }
    }
    setRevealed(r => ({ ...r, [gapId]: (r[gapId] ?? 0) + REVEAL_CHUNK }));
  }, [items, starts, setStart]);
  const [announcement, setAnnouncement] = useState('');
  // The differing row whose field detail is open: the first divergence on load.
  const [expandedKey, setExpandedKey] = useState<string | null>(targetKey);
  const detailEnabled = recordsA !== undefined || recordsB !== undefined;
  // Before the new rows are painted: a step the user takes on them must not be undone
  // by an effect that runs after the click.
  useLayoutEffect(() => {
    setCursorKey(null);
    setUnknownKey(null);
    setRevealed({});
    setMoved(null);
    setExpandedKey(targetKey);
    setAnnouncement('');
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [identity]);
  // Say where the runs first diverge as soon as a comparison loads. After the paint, since
  // a status region that arrives with its text may not be read out; a step taken by then stands.
  useEffect(() => {
    if (fd.kind === 'found') setAnnouncement(said => said || announceDivergence(fd.detail));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [identity]);

  // Say what a further page brought; the notice that asked for it may be gone. Before the
  // paint too, or this would replace what a step on the new rows has just said.
  const spoken = useRef({ identity, comparison });
  const headingRef = useRef<HTMLHeadingElement>(null);
  useLayoutEffect(() => {
    const before = spoken.current;
    spoken.current = { identity, comparison };
    if (before.identity !== identity || before.comparison === comparison) return;
    setAnnouncement(part ? `${describePart(part)} shown.` : 'All calls shown.');
    // The last page takes "Load more" with it.
    if (!part && document.activeElement === document.body) headingRef.current?.focus({ preventScroll: true });
  }, [identity, comparison, part]);

  const goToFirstDivergence = useCallback(() => {
    if (!targetKey) return;
    // Previous/Next continue from the first divergence.
    setCursorKey(targetKey);
    setExpandedKey(targetKey);
    const row = rowsByKey.get(targetKey);
    if (row) setAnnouncement(`First divergence: ${pairName(row)} — ${verdictLabel(row.verdict)}.`);
    showRow(targetKey, 'center');
  }, [targetKey, rowsByKey, showRow]);

  // Scroll the first divergent pair into view when a comparison loads. Focus stays
  // where the user left it; "Go to first divergence" moves it on request.
  useEffect(() => {
    const el = targetKey ? rowEls.current.get(targetKey) : undefined;
    if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'center', behavior: 'smooth' });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [identity]);

  const goToDifference = useCallback((index: number) => {
    if (diffKeys.length === 0) return;
    const i = Math.max(0, Math.min(diffKeys.length - 1, index));
    const key = diffKeys[i];
    const row = rowsByKey.get(key);
    setCursorKey(key);
    setExpandedKey(key);
    if (row) {
      setAnnouncement(
        `Difference ${i + 1} of ${diffKeys.length}${unloaded > 0 ? ' shown' : ''}: ${pairName(row)} — ${verdictLabel(row.verdict)}${row.isFirstDivergence ? ' (first divergence)' : ''}.${
          unloaded > 0 && i === diffKeys.length - 1 ? ` This is the last one shown; ${unloaded} more ${unloaded === 1 ? 'is' : 'are'} in calls that are not loaded.` : ''}`,
      );
    }
    showRow(key);
  }, [diffKeys, rowsByKey, showRow, unloaded]);

  const goToNotCompared = useCallback((index: number) => {
    if (unknownKeys.length === 0) return;
    const i = Math.max(0, Math.min(unknownKeys.length - 1, index));
    const key = unknownKeys[i];
    const row = rowsByKey.get(key);
    setUnknownKey(key);
    setExpandedKey(key);
    if (row) {
      setAnnouncement(`Not compared ${i + 1} of ${unknownKeys.length}: ${pairName(row)} — ${row.notCompared}.`);
    }
    showRow(key);
  }, [unknownKeys, rowsByKey, showRow]);

  const onRowKeyDown = useCallback((e: ReactKeyboardEvent<HTMLTableRowElement>, key: string) => {
    if (e.target !== e.currentTarget) return;
    const modifier = e.metaKey || e.ctrlKey || e.altKey;
    if (modifier) return;
    const letter = singleKeyShortcutsEnabled() && (e.key === 'j' || e.key === 'k');
    // A row moves within its own list: differences, or pairs not compared.
    const unknown = unknownKeys.includes(key);
    const list = unknown ? unknownKeys : diffKeys;
    const go = unknown ? goToNotCompared : goToDifference;
    const at = list.indexOf(key);
    let handled = true;
    if (e.key === 'ArrowDown' || (letter && e.key === 'j')) go(at + 1);
    else if (e.key === 'ArrowUp' || (letter && e.key === 'k')) go(at - 1);
    else if (e.key === 'Home') go(0);
    else if (e.key === 'End') go(list.length - 1);
    else if (e.key === 'Enter' && detailEnabled) setExpandedKey(k => (k === key ? null : key));
    else handled = false;
    if (handled) {
      e.preventDefault();
      // Keep j/k here: the dashboard binds single keys elsewhere too.
      e.stopPropagation();
    }
  }, [diffKeys, unknownKeys, goToDifference, goToNotCompared, detailEnabled]);

  // A click on a differing row selects it (and opens its detail); a click on the
  // row whose detail is open closes it. Clicks inside the detail do not reach here.
  const onRowClick = useCallback((key: string) => {
    if (expandedKey === key && detailEnabled) {
      setExpandedKey(null);
      return;
    }
    if (unknownKeys.includes(key)) goToNotCompared(unknownKeys.indexOf(key));
    else goToDifference(diffKeys.indexOf(key));
  }, [expandedKey, detailEnabled, goToDifference, goToNotCompared, diffKeys, unknownKeys]);

  const closeDetail = useCallback((key: string) => {
    setExpandedKey(null);
    // Back to the row the detail belonged to, so focus is not lost.
    rowEls.current.get(key)?.focus({ preventScroll: true });
  }, []);

  const renderDetail = useCallback((row: AlignedRow) => (
    detailEnabled ? (
      <PairDetail
        row={row}
        pairName={pairName(row)}
        recordsA={recordsA ?? null}
        recordsB={recordsB ?? null}
        onClose={() => closeDetail(row.key)}
      />
    ) : null
  ), [detailEnabled, recordsA, recordsB, closeDetail]);

  const currentKey = cursor >= 0 ? diffKeys[cursor] ?? null : null;

  // Ids several pairs of a stream carry on one side: a link could not say which.
  const sharedIds = useMemo(() => {
    const seen = new Set<string>();
    const shared = new Set<string>();
    for (const r of rowsByKey.values()) {
      for (const key of [`A ${r.stream} ${r.idA}`, `B ${r.stream} ${r.idB}`]) {
        if (seen.has(key)) shared.add(key);
        seen.add(key);
      }
    }
    return shared;
  }, [rowsByKey]);
  // The records of each side that a loaded capsule holds exactly once.
  const held = useMemo(() => {
    const of = (records: StreamRecords | null | undefined) => records ? {
      model_calls: uniqueIds(records.model_calls, 'model_calls'),
      tool_calls: uniqueIds(records.tool_calls, 'tool_calls'),
    } : null;
    return { A: of(recordsA), B: of(recordsB) };
  }, [recordsA, recordsB]);
  const renderId = useCallback<RenderId>((row, side, tabIndex) => {
    const id = side === 'A' ? row.idA : row.idB;
    if (id === null) return null;
    if (sharedIds.has(`${side} ${row.stream} ${id}`) || held[side]?.[row.stream].has(id) === false) return id;
    return (
      <RecordLink side={side} runId={side === 'A' ? comparison.runA : comparison.runB}
        stream={row.stream} recordId={id} tabIndex={tabIndex} onOpen={onOpenInvestigation} />
    );
  }, [sharedIds, held, comparison.runA, comparison.runB, onOpenInvestigation]);
  const activeKey = expandedKey ?? currentKey ?? targetKey;
  const divergedRow = targetKey ? rowsByKey.get(targetKey) : undefined;
  // `aria-controls` may only name a row that is on the page.
  const targetDrawn = STREAMS.some(s => items[s].slice(starts[s], starts[s] + WINDOW_ROWS).some(i => i.kind === 'row' && i.row.key === targetKey));
  const navButton = 'rounded border border-[var(--color-border-strong)] px-2.5 py-1 text-xs font-medium text-[var(--color-text)] hover:bg-[var(--color-bg-raised)] disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]';

  return (
    <section aria-labelledby={headingId} className="space-y-3" data-testid="aligned-diff">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 ref={headingRef} tabIndex={-1} id={headingId} className="text-lg font-medium tracking-tight text-[var(--color-text)]">Aligned comparison</h2>
          <p className="text-[11px] text-[var(--color-text-muted)]">
            Model and tool calls paired by the server's diff engine (the one <code>nova diff</code> runs), in alignment order. Record ids only — no prompt, response or tool content.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div role="group" aria-label="Step through differences" aria-describedby={`${prefix}-nav-help`} className="flex items-center gap-1">
            <button
              type="button"
              className={navButton}
              disabled={diffKeys.length === 0 || cursor <= 0}
              onClick={() => goToDifference(cursor - 1)}
            >
              Previous difference
            </button>
            <button
              type="button"
              className={navButton}
              disabled={diffKeys.length === 0 || cursor >= diffKeys.length - 1}
              onClick={() => goToDifference(cursor + 1)}
            >
              Next difference
            </button>
            {unknownKeys.length > 0 && (
              <button type="button" className={navButton} onClick={() => goToNotCompared((unknownCursor + 1) % unknownKeys.length)}>
                Next pair not compared
              </button>
            )}
          </div>
          <label className="flex items-center gap-1.5 text-xs text-[var(--color-text-muted)]">
            <input type="checkbox" checked={onlyDifferences} onChange={e => { setOnlyDifferences(e.target.checked); setMoved(null); }} />
            Show only differences
          </label>
        </div>
      </header>
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        {([['Run A', comparison.runA], ['Run B', comparison.runB]] as const).map(([name, runId]) => (
          <InvestigationLinks key={name} name={name} runId={runId} targets={['run', 'evidence']} onOpen={onOpenInvestigation} />
        ))}
      </div>
      <p id={`${prefix}-nav-help`} className="text-[11px] text-[var(--color-text-faint)]">
        {diffKeys.length === 0
          ? unloaded > 0 ? 'No changed, added or removed call among the calls shown.' : 'No changed, added or removed call to step through.'
          : `${diffKeys.length} differing pair${diffKeys.length !== 1 ? 's' : ''}${unloaded > 0 ? ' shown' : ''}, model calls first, then tool calls (list order, not time order). On a differing row, ↓/↑ (or j/k) move to the next or previous one; Home and End go to the first and last.${detailEnabled ? ' The selected pair’s fields open beneath its row (Enter or a click on a row opens or closes them); Tab moves into them.' : ''}`}
      </p>
      <p role="status" aria-live="polite" className="sr-only" data-testid="difference-announcement">{announcement}</p>

      <div role="status">
        <OverallVerdict c={comparison} />
        {comparison.notCaptured.map(line => (
          <p key={line} className="text-sm text-[var(--color-status-pending)]" data-testid="records-not-captured">{line}</p>
        ))}
        {comparison.notComparedCount > 0 && (
          <p className="text-sm text-[var(--color-status-pending)]" data-testid="content-not-compared">
            {notComparedNotice(uncompared.map(r => r.notCompared ?? ''), comparison.notComparedCount)}
          </p>
        )}
        {comparison.requestSettings.map(line => (
          <p key={line} className="text-sm text-[var(--color-status-pending)]" data-testid="request-settings-note">{line}</p>
        ))}
        {comparison.approximateStreams.length > 0 && (
          <p className="text-sm text-[var(--color-status-pending)]" data-testid="approximate-alignment">
            {approximateNotice(comparison.approximateStreams)}
          </p>
        )}
      </div>

      <div className="rounded border border-[var(--color-border)] p-3" role="group" aria-label="First divergence">
        <p className="text-[11px] font-semibold uppercase tracking-wide text-[var(--color-text-muted)]">First divergence</p>
        {fd.kind === 'found' && (
          <div className="mt-1 space-y-1">
            <p className="text-sm text-[var(--color-text)]">{describeDivergence(fd.detail)}</p>
            <p className="text-xs font-mono text-[var(--color-text-muted)]">
              Run A: {fd.detail.indexA !== null ? <>step {fd.detail.indexA}{fd.detail.recordIdA ? <> · {divergedRow ? renderId(divergedRow, 'A') : fd.detail.recordIdA}</> : null}</> : 'no call (added in B)'}
              {' · '}
              Run B: {fd.detail.indexB !== null ? <>step {fd.detail.indexB}{fd.detail.recordIdB ? <> · {divergedRow ? renderId(divergedRow, 'B') : fd.detail.recordIdB}</> : null}</> : 'no call (removed in B)'}
            </p>
            <p className="text-[11px] text-[var(--color-text-faint)]">{describeTimeline(fd.detail)}</p>
            {mayHaveDivergedEarlier(comparison) && (
              <p className="text-[11px] text-[var(--color-status-pending)]">{EARLIER_DIVERGENCE_NOTE}</p>
            )}
            {fd.rowKey ? (
              <button
                type="button"
                onClick={goToFirstDivergence}
                aria-controls={targetDrawn ? domId(fd.rowKey) : undefined}
                className="mt-1 rounded border border-[var(--color-accent)] px-2.5 py-1 text-xs font-medium text-[var(--color-accent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]"
              >
                Go to first divergence
              </button>
            ) : (
              <p className="text-[11px] text-[var(--color-text-muted)]">
                {fd.notLoaded
                  ? 'The pair is not among the calls shown: it is in the part that is not loaded.'
                  : 'The pair is not marked in the table: its records carry no unique id to match it by.'}
              </p>
            )}
          </div>
        )}
        {fd.kind === 'none' && (
          <p className="mt-1 text-sm text-[var(--color-text)]">
            None in model or tool calls.
            {comparison.hasChanges && (comparison.environmentChanges > 0 || comparison.outputChanges > 0)
              ? ` The runs differ in ${[
                  comparison.environmentChanges > 0 ? `the environment (${comparison.environmentChanges})` : '',
                  comparison.outputChanges > 0 ? `outputs (${comparison.outputChanges})` : '',
                ].filter(Boolean).join(' and ')}: see the structural diff below.`
              : ''}
          </p>
        )}
        {fd.kind === 'not_derivable' && (
          <p className="mt-1 text-sm text-[var(--color-text)]">Not derivable. {fd.why}</p>
        )}
      </div>

      {part && (
        <PartNotice shown={`${describePart(part)} shown.`} more={more}>
          The verdict, the counts and the first divergence are of the whole comparison.
          {unloaded > 0
            ? ` ${unloaded} difference${unloaded === 1 ? ' is' : 's are'} in calls that are not loaded: “Next difference” does not reach ${unloaded === 1 ? 'it' : 'them'}.`
            : ' No changed, added or removed call is among those not loaded.'}
        </PartNotice>
      )}
      {STREAMS.map(stream => (
        <StreamTable key={stream} stream={stream} part={part && isPart(part[stream]) ? part[stream] : null} unknownNotLoaded={comparison.notComparedCount - uncompared.length} rows={comparison.rows[stream]} items={items[stream]} start={starts[stream]} onPage={onPage} tableRef={tableRef} onlyDifferences={onlyDifferences} rowRef={rowRef} domId={domId} onRowKeyDown={onRowKeyDown} currentKey={currentKey} onRowClick={onRowClick} canExpand={detailEnabled} expandedKey={expandedKey} renderDetail={renderDetail} onReveal={onReveal} inconclusive={comparison.serverIncomplete || comparison.skippedLines > 0 || comparison.approximateStreams.includes(stream)} runsDiffer={comparison.hasChanges} activeKey={activeKey} renderId={renderId} />
      ))}

      {recordsA && (
        <TimelineView
          key={`${comparison.runA} ${comparison.runB}`}
          baseline={comparison.runA}
          runs={timelineRuns}
          names={['Run B']}
          records={recordsA}
        />
      )}

      <CopyCliCommand runA={cliRef(comparison.runA, recordsA)} runB={cliRef(comparison.runB, recordsB)} />
    </section>
  );
}
