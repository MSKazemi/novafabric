/**
 * Dense, virtualized data table shared across tabs.
 *
 * Virtual scrolling (TanStack Virtual) keeps thousands of rows smooth; built-in
 * sort, sticky header, row-click, a row-actions slot, and integrated
 * loading/empty/error states mean new tabs get a consistent, performant table
 * without re-implementing it each time.
 */
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { clsx } from 'clsx';
import { SkeletonRows } from './Skeleton';
import EmptyState from './EmptyState';
import { ErrorBox } from '../dashboard/helpers';

export interface Column<T> {
  key: string;
  header: ReactNode;
  /** Cell renderer; defaults to String(row[key]). */
  render?: (row: T, index: number) => ReactNode;
  /** Value extractor for sorting; enables the sort toggle on this column. */
  sortValue?: (row: T) => string | number;
  /** Tailwind width/grow class, e.g. "w-32" or "flex-1". */
  className?: string;
  align?: 'left' | 'right' | 'center';
}

interface DataTableProps<T> {
  columns: Column<T>[];
  rows: T[];
  /** Accessible name of the table, where no heading beside it says what it holds. */
  label?: string;
  rowKey: (row: T, index: number) => string;
  loading?: boolean;
  error?: string | null;
  onRetry?: () => void;
  empty?: ReactNode;
  onRowClick?: (row: T) => void;
  /** Per-row trailing controls. */
  rowActions?: (row: T) => ReactNode;
  /**
   * Width class of the row-actions column. The header and every row use the same
   * one, or the headers stand beside the wrong cells.
   */
  rowActionsClassName?: string;
  /**
   * Narrowest width in px at which every column can still be read. On a smaller
   * screen the table scrolls sideways in its own box; without it a `flex-1`
   * column shrinks to nothing and its text disappears.
   */
  minWidth?: number;
  /** Fixed row height in px (virtualization estimate). */
  rowHeight?: number;
  /** Max viewport height for the scroll area. */
  maxHeight?: number;
  /**
   * Infinite scroll: called when the user scrolls near the last row.
   * Pair with usePaginatedQuery — pass its loadMore when hasMore && !loadingMore.
   */
  onEndReached?: () => void;
  /** Footer slot below the scroll area (TruncationNotice, summaries). */
  footer?: ReactNode;
  className?: string;
}

const ALIGN: Record<NonNullable<Column<unknown>['align']>, string> = {
  left: 'text-left justify-start',
  right: 'text-right justify-end',
  center: 'text-center justify-center',
};

export default function DataTable<T>({
  columns,
  rows,
  label,
  rowKey,
  loading = false,
  error = null,
  onRetry,
  empty,
  onRowClick,
  rowActions,
  rowActionsClassName = 'w-24',
  minWidth,
  rowHeight = 40,
  maxHeight = 560,
  onEndReached,
  footer,
  className = '',
}: DataTableProps<T>) {
  const parentRef = useRef<HTMLDivElement>(null);
  /**
   * Key of the body row that holds keyboard focus. Virtualization unmounts rows
   * scrolled out of view; when the focused one goes, focus would fall to
   * <body>. The layout effect below parks it on the scroller instead.
   */
  const focusedRowKey = useRef<string | null>(null);
  const [sort, setSort] = useState<{ key: string; dir: 'asc' | 'desc' } | null>(null);

  const sorted = useMemo(() => {
    if (!sort) return rows;
    const col = columns.find((c) => c.key === sort.key);
    if (!col?.sortValue) return rows;
    const get = col.sortValue;
    const dir = sort.dir === 'asc' ? 1 : -1;
    return [...rows].sort((a, b) => {
      const va = get(a);
      const vb = get(b);
      if (va < vb) return -1 * dir;
      if (va > vb) return 1 * dir;
      return 0;
    });
  }, [rows, sort, columns]);

  const virt = useVirtualizer({
    count: sorted.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => rowHeight,
    overscan: 12,
  });

  const toggleSort = (key: string) => {
    setSort((prev) => {
      if (!prev || prev.key !== key) return { key, dir: 'asc' };
      if (prev.dir === 'asc') return { key, dir: 'desc' };
      return null;
    });
  };

  // Infinite scroll: fire onEndReached when the last virtual row comes into
  // view. The virtualizer's item list is the cheapest reliable signal.
  const virtualItems = virt.getVirtualItems();
  const lastVisibleIndex = virtualItems.length > 0 ? virtualItems[virtualItems.length - 1].index : -1;
  const endReachedRef = useRef(onEndReached);
  endReachedRef.current = onEndReached;
  useEffect(() => {
    if (!endReachedRef.current) return;
    if (sorted.length > 0 && lastVisibleIndex >= sorted.length - 4) {
      endReachedRef.current();
    }
  }, [lastVisibleIndex, sorted.length]);

  // Runs after every commit: if the focused row was unmounted (scrolled out,
  // filtered away) and focus fell to <body>, move it to the scroll container.
  useLayoutEffect(() => {
    if (focusedRowKey.current === null) return;
    const active = document.activeElement;
    if (active && active !== document.body) return;
    focusedRowKey.current = null;
    parentRef.current?.focus({ preventScroll: true });
  });

  if (error) return <ErrorBox message={error} onRetry={onRetry} />;
  if (loading) return <SkeletonRows rows={8} />;
  if (sorted.length === 0) {
    return <>{empty ?? <EmptyState message="No data." />}</>;
  }

  // A box that scrolls must be reachable from the keyboard (WCAG 2.1.1). A sort
  // button, a clickable row or a row action already takes focus inside it.
  const hasTabStop = Boolean(onRowClick || rowActions) || columns.some((c) => c.sortValue);
  // Up and down, only a focusable row or row action scrolls the body by keyboard.
  const scrollsDown = !onRowClick && !rowActions && sorted.length * rowHeight > maxHeight;

  return (
    <div className={clsx('rounded border border-[var(--color-border)] overflow-hidden', className)}>
      {/* ARIA table semantics on the div layout: the body is virtualized, so
          aria-rowcount / aria-rowindex give screen readers the real size and position.
          Not on the frame around it: a table may hold only rows, and the frame has the footer. */}
      <div
        role="table"
        aria-label={label}
        aria-rowcount={sorted.length + 1}
        data-testid="table-scroll"
        className="relative overflow-x-auto"
        tabIndex={minWidth !== undefined && !hasTabStop ? 0 : undefined}
      >
      <div role="presentation" style={{ minWidth }}>
      {/* Header */}
      <div
        role="row"
        aria-rowindex={1}
        className="flex items-center gap-3 px-3 py-2 bg-[var(--color-bg-sunken)] border-b border-[var(--color-border)] text-2xs font-semibold uppercase tracking-wider text-[var(--color-text-faint)]"
      >
        {columns.map((col) => (
          <div
            key={col.key}
            role="columnheader"
            aria-sort={sort?.key === col.key ? (sort.dir === 'asc' ? 'ascending' : 'descending') : undefined}
            className={clsx('flex items-center gap-1', col.className ?? 'flex-1', ALIGN[col.align ?? 'left'])}
          >
            {col.sortValue ? (
              <button
                type="button"
                onClick={() => toggleSort(col.key)}
                className="inline-flex items-center gap-1 hover:text-[var(--color-text)] transition-colors uppercase"
              >
                {col.header}
                <span aria-hidden="true" className="text-2xs">
                  {sort?.key === col.key ? (sort.dir === 'asc' ? '▲' : '▼') : '↕'}
                </span>
              </button>
            ) : (
              col.header
            )}
          </div>
        ))}
        {rowActions && (
          <div role="columnheader" className={clsx('relative shrink-0', rowActionsClassName)}>
            <span className="sr-only">Actions</span>
          </div>
        )}
      </div>

      {/* Virtualized body. tabIndex=-1: focus lands here when a focused row unmounts. It is in
          the tab order only when nothing inside it can take focus. */}
      <div
        ref={parentRef}
        role="rowgroup"
        tabIndex={scrollsDown ? 0 : -1}
        className={clsx('overflow-y-auto', scrollsDown ? 'focus-visible:outline-offset-[-2px]' : 'focus:outline-none')}
        style={{ maxHeight }}
      >
        <div role="presentation" style={{ height: virt.getTotalSize(), position: 'relative' }}>
          {virt.getVirtualItems().map((vi) => {
            const row = sorted[vi.index];
            const key = rowKey(row, vi.index);
            return (
              <div
                key={key}
                role="row"
                aria-rowindex={vi.index + 2}
                className={clsx(
                  'absolute left-0 right-0 flex items-center gap-3 px-3 border-b border-[var(--color-border)] text-xs text-[var(--color-text)]',
                  onRowClick && 'cursor-pointer hover:bg-[var(--color-bg-raised)] transition-colors focus-visible:outline-offset-[-2px]',
                )}
                style={{ top: 0, transform: `translateY(${vi.start}px)`, height: vi.size }}
                onClick={onRowClick ? () => onRowClick(row) : undefined}
                // A clickable row must be reachable and operable from the keyboard
                // too (WCAG 2.1.1): Tab to it, Enter or Space activates it. Its
                // accessible name is its cells' text (rows take name from content).
                tabIndex={onRowClick ? 0 : undefined}
                // Focus on the row or inside it (row actions). On blur, a row still
                // in the document means focus moved on (Tab, click); a detached row
                // was unmounted, so the key stays for the layout effect to handle.
                onFocus={() => { focusedRowKey.current = key; }}
                onBlur={(e) => { if (e.currentTarget.isConnected) focusedRowKey.current = null; }}
                onKeyDown={onRowClick ? (e) => {
                  if (e.target !== e.currentTarget) return; // keys inside row actions
                  if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onRowClick(row); }
                } : undefined}
              >
                {columns.map((col) => (
                  <div
                    key={col.key}
                    role="cell"
                    className={clsx('truncate flex items-center', col.className ?? 'flex-1', ALIGN[col.align ?? 'left'])}
                  >
                    {col.render ? col.render(row, vi.index) : String((row as Record<string, unknown>)[col.key] ?? '')}
                  </div>
                ))}
                {rowActions && (
                  <div
                    role="cell"
                    className={clsx('flex items-center gap-1 shrink-0', rowActionsClassName)}
                    onClick={(e) => e.stopPropagation()}
                  >
                    {rowActions(row)}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>
      </div>
      </div>

      {footer}
    </div>
  );
}
