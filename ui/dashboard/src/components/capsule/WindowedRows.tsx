/**
 * The rows of a long trace tab (Waterfall, Thread): only those in view are in
 * the page. What drawing every row gave for free is kept on purpose:
 *
 * - the selected, the focused and the last found row are always drawn, so
 *   `?event=`, "Jump to first failure" and focus never point at a missing row;
 * - the list is one Tab stop: arrow keys, Page Up/Down, Home and End move
 *   between rows, drawn or not; Tab goes through the current row's controls;
 * - a row keeps its key when more of the run is loaded, and with it the focus;
 * - each row says its place in the whole list (`aria-posinset`/`aria-setsize`);
 * - "Find in trace" searches every row, which the browser's find cannot.
 */
import {
  useCallback, useLayoutEffect, useMemo, useRef, useState,
  type FocusEvent, type KeyboardEvent, type ReactNode,
} from 'react';
import {
  defaultRangeExtractor, measureElement, observeElementRect, useVirtualizer, type Range,
} from '@tanstack/react-virtual';
import { clsx } from 'clsx';
import Button from '../ui/primitives/Button';
import Input from '../ui/primitives/Input';
import { matchingRows, rowForKey, rowOfKey, stepMatch, withKept } from './rowFind';

/** Height of the box, and what is assumed where nothing can be measured (a hidden tab, jsdom). */
const BOX_PX = 600;
/** Never taller than the page's view, so that a row in view in the box can be in view on the page. */
const BOX_HEIGHT = `min(${BOX_PX}px, 80vh)`;

export interface WindowedRowsProps {
  /** Spoken name of the list. */
  label: string;
  /** One key per row, unique, the same for a row whatever is loaded around it. Keep it stable between renders. */
  keys: readonly string[];
  /** Row height in px; a first guess when `measured`. */
  rowHeight: number;
  /** Rows differ in height: measure each one once it is drawn. */
  measured?: boolean;
  /** The shared selection ('' = none) and the row that shows it (-1 = no row does). */
  selectedKey: string;
  selectedIndex: number;
  /** What "Find in trace" searches in a row. Keep it stable between renders. */
  textOf: (index: number) => string;
  /** Spoken name of a found row. */
  nameOf: (index: number) => string;
  /** False when a row holds no button: then the row itself takes the focus. */
  hasControl: (index: number) => boolean;
  /** `tabIndex` belongs on every button of the row. */
  renderRow: (index: number, tabIndex: 0 | -1) => ReactNode;
  /** Rows inside collapsed spans: not listed, so not searched. */
  hiddenCount?: number;
  /** The run has records that are not loaded: they are not listed, so not searched. */
  partial?: boolean;
  /** What `textOf` leaves out of a row, said beside the search result. */
  searchNote?: string;
}

export default function WindowedRows({
  label, keys, rowHeight, measured = false, selectedKey, selectedIndex,
  textOf, nameOf, hasControl, renderRow, hiddenCount = 0, partial = false, searchNote,
}: WindowedRowsProps) {
  const boxRef = useRef<HTMLDivElement>(null);
  const count = keys.length;
  // Held by key: records loaded later can come before the row.
  const placeOf = (row: number) => ({ row, key: keys[row] ?? '' });
  const [at, setAt] = useState(() => placeOf(Math.max(0, selectedIndex)));
  const active = useMemo(() => rowOfKey(keys, at), [keys, at]);
  const setActiveRow = (row: number) => setAt(placeOf(row));

  const [query, setQuery] = useState('');
  // A found row is an index, so it means nothing once the rows are others.
  const [found, setFound] = useState<{ row: number; rows: typeof textOf } | null>(null);
  const foundRow = found && found.rows === textOf ? found.row : -1;
  const searching = query.trim() !== '';
  // Built on the first search, then kept: a run can hold thousands of long texts.
  const texts = useMemo(() => {
    let built: string[] | null = null;
    return () => (built ??= Array.from({ length: count }, (_, i) => textOf(i).toLowerCase()));
  }, [count, textOf]);
  const matches = useMemo(() => (searching ? matchingRows(texts(), query) : []), [searching, texts, query]);

  const rangeExtractor = useCallback(
    (range: Range) => withKept(defaultRangeExtractor(range), [active, selectedIndex, foundRow], range.count),
    [active, selectedIndex, foundRow],
  );
  const virtualizer = useVirtualizer<HTMLDivElement, HTMLDivElement>({
    count,
    getScrollElement: () => boxRef.current,
    estimateSize: () => rowHeight,
    getItemKey: useCallback((i: number) => keys[i] ?? i, [keys]),
    overscan: 8,
    rangeExtractor,
    initialRect: { width: 0, height: BOX_PX },
    observeElementRect: (instance, cb) => observeElementRect(
      instance, rect => cb(rect.height > 0 ? rect : { width: rect.width, height: BOX_PX }),
    ),
    measureElement: (el, entry, instance) => measureElement(el, entry, instance) || rowHeight,
  });

  // The list scrolls inside its box, and the box can itself be partly outside the
  // page's view. The whole box, not the row: rows still move as they are measured.
  const showBox = () => boxRef.current?.scrollIntoView?.({ block: 'nearest' });

  // Bring a new selection into view once. Not on a click (the row is in view
  // already), and not when rows above it are collapsed or expanded later.
  const shownKey = useRef('');
  useLayoutEffect(() => {
    if (!selectedKey) { shownKey.current = ''; return; }
    if (selectedIndex < 0 || shownKey.current === selectedKey) return;
    shownKey.current = selectedKey;
    setActiveRow(selectedIndex);
    const inView = virtualizer.getOffsetForIndex(selectedIndex, 'auto')?.[1] === 'auto';
    if (!inView) virtualizer.scrollToIndex(selectedIndex, { align: 'center' });
  }, [selectedKey, selectedIndex, virtualizer]);

  // A key can go to a row that is not drawn yet: focus it once it is.
  const focusNext = useRef<number | null>(null);
  useLayoutEffect(() => {
    const index = focusNext.current;
    if (index === null) return;
    const row = boxRef.current?.querySelector<HTMLElement>(`[data-index="${index}"]`);
    if (!row) return;
    focusNext.current = null;
    (row.querySelector<HTMLElement>('button') ?? row).focus();
    // Rows drawn for the first time can push it out again as they are measured.
    virtualizer.scrollToIndex(index, { align: 'auto' });
    showBox();
  });

  const rowOf = (target: EventTarget): number => {
    const row = (target as HTMLElement).closest<HTMLElement>('[data-index]');
    return row ? Number(row.dataset.index) : -1;
  };

  function onFocus(e: FocusEvent) {
    const index = rowOf(e.target);
    if (index >= 0) setActiveRow(index);
  }

  function onKeyDown(e: KeyboardEvent) {
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    const from = rowOf(e.target);
    if (from < 0) return;
    const page = virtualizer.range ? virtualizer.range.endIndex - virtualizer.range.startIndex : 1;
    const to = rowForKey(e.key, from, count, page);
    if (to === null) return;
    e.preventDefault();
    e.stopPropagation();
    if (to === from) return;
    focusNext.current = to;
    setActiveRow(to);
  }

  function goTo(row: number) {
    if (row < 0) { setFound(null); return; }
    setFound({ row, rows: textOf });
    setActiveRow(row);
    virtualizer.scrollToIndex(row, { align: 'center' });
    showBox();
  }

  function onQuery(next: string) {
    setQuery(next);
    // Like the browser's find: stay on a row that still matches.
    const from = foundRow >= 0 ? foundRow : active;
    goTo(next.trim() ? stepMatch(matchingRows(texts(), next), from - 1, 1) : -1);
  }

  const step = (dir: 1 | -1) => goTo(stepMatch(matches, foundRow >= 0 ? foundRow : active, dir));
  const position = matches.indexOf(foundRow);

  return (
    <div>
      <div role="search" aria-label={`Find in ${label}`} className="flex items-center gap-2 px-2 py-1 flex-wrap">
        <Input
          type="search"
          aria-label="Find in trace"
          placeholder="Find in trace"
          title="Searches every row. The browser's own find sees only the rows on screen."
          className="max-w-[240px]"
          value={query}
          onChange={e => onQuery(e.target.value)}
          onKeyDown={e => {
            if (e.key !== 'Enter') return;
            e.preventDefault();
            step(e.shiftKey ? -1 : 1);
          }}
        />
        <Button size="sm" disabled={matches.length === 0} onClick={() => step(-1)} aria-label="Previous match">Previous</Button>
        <Button size="sm" disabled={matches.length === 0} onClick={() => step(1)} aria-label="Next match">Next</Button>
        <p role="status" data-testid="trace-find-status" className="text-2xs text-[var(--color-text-muted)]">
          {searching && (matches.length === 0
            ? partial ? 'No loaded row matches.' : 'No row matches.'
            : position < 0 ? `${matches.length} matching rows` : `${position + 1} of ${matches.length}`)}
          {searching && position >= 0 && (
            <span className="sr-only">{`: ${nameOf(foundRow)}, row ${foundRow + 1} of ${count}`}</span>
          )}
          {searching && hiddenCount > 0 && ` (${hiddenCount} rows in collapsed spans not searched)`}
          {searching && partial && ' (calls that are not loaded are not searched)'}
          {searching && searchNote && ` ${searchNote}`}
        </p>
        <span className="ml-auto text-2xs text-[var(--color-text-muted)]">{count} rows{partial && ' loaded'}</span>
      </div>
      <div
        ref={boxRef}
        data-testid="trace-window"
        className="rounded border border-[var(--color-border)] overflow-x-hidden overflow-y-auto [scrollbar-gutter:stable] mt-1"
        style={{ maxHeight: BOX_HEIGHT }}
      >
        <div
          role="list"
          aria-label={label}
          className="relative"
          style={{ height: virtualizer.getTotalSize() }}
          onFocus={onFocus}
          onKeyDown={onKeyDown}
        >
          {virtualizer.getVirtualItems().map(item => (
            <div
              key={item.key}
              ref={measured ? virtualizer.measureElement : undefined}
              role="listitem"
              data-index={item.index}
              data-found={item.index === foundRow ? 'true' : undefined}
              aria-posinset={item.index + 1}
              aria-setsize={count}
              tabIndex={hasControl(item.index) ? undefined : item.index === active ? 0 : -1}
              className={clsx(
                'absolute top-0 left-0 w-full focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--color-accent)]',
                item.index === foundRow && 'ring-2 ring-inset ring-[var(--color-status-pending)]',
              )}
              style={{ transform: `translateY(${item.start}px)`, height: measured ? undefined : rowHeight }}
            >
              {renderRow(item.index, item.index === active ? 0 : -1)}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
