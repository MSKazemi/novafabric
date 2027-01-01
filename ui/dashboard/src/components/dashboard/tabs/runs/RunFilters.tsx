/**
 * Runs list header: title + freshness indicator, display-limit note, search
 * box with the way into "Search inside runs", filter bar, status chips, sort,
 * and behind "More filters" the date range and the E2 saved-views preset bar.
 * Extracted from the former RunsTab monolith.
 */
import { useCallback, useEffect, useId, useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import RunsSavedViewsBar from './RunsSavedViewsBar';
import MoreFilters from './MoreFilters';
import FreshnessIndicator from '../../../ui/FreshnessIndicator';
import type { LiveTracker } from '../../../../lib/freshness';
import type { Tab } from '../../Sidebar';
import type { StatusFilter, RunSort } from './types';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { endUrlBrowse } from '../../../../lib/useUrlState';

/** Typing is applied to the query after this long without a keystroke (ms). */
const SEARCH_DEBOUNCE_MS = 250;

export interface RunFiltersProps {
  visibleCount: number;
  totalApprox: number;
  liveConnected: boolean;
  /** Why there are no live updates at all, shown in words; null when there are. */
  liveNotice?: string | null;
  /**
   * Freshness of the streamed list ("live", "reconnecting…", "offline — showing
   * data from HH:MM"). When given it replaces the bare "live" dot.
   */
  liveTracker?: LiveTracker;
  /** The in-memory cap of the streamed list and whether it has been reached. */
  listCap?: { max: number; capped: boolean };
  onNavigate?: (tab: Tab) => void;
  /** Opens the sessions that group runs. */
  onShowSessions?: () => void;
  refresh: () => void;
  search: string;
  setSearch: (v: string) => void;
  statusFilter: StatusFilter;
  setStatusFilter: (v: StatusFilter) => void;
  sort: RunSort;
  setSort: (v: RunSort) => void;
  since: string;
  setSince: (v: string) => void;
  until: string;
  setUntil: (v: string) => void;
  /** "Search inside runs", on the line under the search box. */
  contentSearch?: ReactNode;
  /** ADR-0232 filter bar, rendered under the search box. */
  filterBar?: ReactNode;
  /** When a filter-bar filter is applied it owns the list: search + status yield to it. */
  filterActive?: boolean;
  /** Applied filter + scope, so a saved view captures the whole view state. */
  filterText?: string;
  filterScope?: string;
  applyFilter?: (text: string, scope: string) => void;
}

export default function RunFilters({
  visibleCount,
  totalApprox,
  liveConnected,
  liveNotice,
  liveTracker,
  listCap,
  onNavigate,
  onShowSessions,
  refresh,
  search,
  setSearch,
  statusFilter,
  setStatusFilter,
  sort,
  setSort,
  since,
  setSince,
  until,
  setUntil,
  contentSearch,
  filterBar,
  filterActive = false,
  filterText = '',
  filterScope = 'node',
  applyFilter,
}: RunFiltersProps) {
  // With no stream on this server "reconnecting…" would mislead: the notice says
  // why instead. A refusal is still said.
  const searchHintId = useId();
  const noticeOnly = Boolean(liveNotice) && !liveTracker?.refused;
  // The box holds what is typed; `search` is what is applied.
  const [draft, setDraft] = useState(search);
  const [applied, setApplied] = useState(search);
  // What the box itself applied last, until it comes back as `search`. A key can be
  // handled between the two on a slow page: that text is newer and must stay.
  const [sent, setSent] = useState<string | null>(null);
  if (search !== applied) {
    setApplied(search);
    setSent(null);
    if (search !== sent) setDraft(search); // set elsewhere (saved view, Back): show it
  }
  const applyDraft = useCallback(() => {
    setSent(draft);
    setSearch(draft);
  }, [draft, setSearch]);
  useEffect(() => {
    if (draft === search) return;
    const timer = setTimeout(applyDraft, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [draft, search, applyDraft]);
  return (
    <header className="px-3 py-2 border-b border-[var(--color-border)] space-y-1 shrink-0">
      <div className="space-y-0.5">
        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
          <h2 className="text-xs font-medium text-[var(--color-text)] whitespace-nowrap">
            Runs
            <span className="text-[var(--color-text-faint)] font-mono ml-1.5">
              ({visibleCount}{totalApprox > visibleCount ? ` of ~${totalApprox}` : ''})
            </span>
          </h2>
          <div className="flex items-center gap-3 whitespace-nowrap">
            {onNavigate && (
              <button
                onClick={() => onNavigate('commands')}
                className="inline-flex min-h-6 min-w-6 items-center text-[10px] text-[var(--color-accent)] hover:underline"
              >
                ▶ Capture new run
              </button>
            )}
            <button onClick={refresh} className="inline-flex min-h-6 min-w-6 items-center text-[10px] text-[var(--color-text-muted)] hover:text-[var(--color-text)]">↻ refresh</button>
          </div>
        </div>
        {/* The filter bar's results come from a one-shot query, not the stream: no freshness claim. */}
        {liveTracker && !filterActive && !noticeOnly && (
          <FreshnessIndicator tracker={liveTracker} subject="Runs list" />
        )}
        {!liveTracker && liveConnected && (
          <span
            title="Live stream connected — new runs appear automatically"
            className="flex items-center gap-1 text-2xs font-mono text-[var(--color-status-success)]"
          >
            <span className="w-1.5 h-1.5 rounded-full bg-[var(--color-status-success)] animate-pulse inline-block" />
            live
          </span>
        )}
      </div>
      {liveNotice && (
        <p className="text-2xs text-[var(--color-text)]" role="note">{liveNotice}</p>
      )}
      {listCap?.capped && !filterActive && (
        <p className="text-2xs text-[var(--color-text-muted)]" role="note">
          Showing the latest {listCap.max.toLocaleString()} runs (display limit); older ones drop off as new runs arrive.
          Narrow the search or date range to reach older runs.
        </p>
      )}
      <div className="space-y-0.5">
        <input
          type="search"
          aria-label="Search run_id or command"
          aria-describedby={searchHintId}
          disabled={filterActive}
          title={filterActive ? 'The filter bar is applied — clear it to use free-text search' : undefined}
          value={draft}
          onChange={e => setDraft(e.target.value)}
          onKeyDown={e => {
            if (e.key !== 'Enter') return;
            // Applying new text loads by itself; unchanged text is asked for again.
            if (draft === search) refresh();
            else applyDraft();
          }}
          placeholder="Search run_id or command…"
          className={`${FIELD_EDGE} w-full text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none disabled:opacity-50`}
        />
        <div className="flex items-center justify-between gap-2">
          {/* Text, not a longer placeholder: a placeholder is cut in this column and goes away on typing. */}
          <p id={searchHintId} className="min-w-0 text-2xs leading-tight text-[var(--color-text-muted)]">
            {filterActive ? 'Off while a filter is applied: clear the filter to search.' : 'Ids and commands, as you type; Enter searches now.'}
          </p>
          {contentSearch}
        </div>
      </div>
      {filterBar}
      <div className="flex gap-2 flex-wrap" role="group" aria-label="Run status">
        {(['all', 'running', 'success', 'failure', 'partial', 'error', 'aborted'] as StatusFilter[]).map(s => (
          <button
            key={s}
            type="button"
            aria-pressed={statusFilter === s}
            disabled={filterActive}
            title={filterActive ? `Use status:${s === 'all' ? '<value>' : s} in the filter bar` : undefined}
            onClick={() => { setStatusFilter(s); }}
            className={clsx(
              'px-2 py-0.5 rounded border text-[10px] uppercase tracking-wider font-medium transition-colors disabled:opacity-50',
              statusFilter === s
                ? 'bg-[var(--color-accent)] text-[var(--color-accent-fg)] border-[var(--color-accent)]'
                : 'border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)]',
            )}
          >
            {s}
          </button>
        ))}
      </div>
      <MoreFilters
        since={since}
        until={until}
        onClearDates={() => { setSince(''); setUntil(''); }}
        sort={(
          <>
            {/* On this line, not in the header: there it wraps and costs a row of runs. */}
            {onShowSessions && (
              <button
                type="button"
                onClick={onShowSessions}
                className="inline-flex min-h-6 shrink-0 items-center rounded border border-[var(--color-border)] px-2 py-0.5 text-[var(--color-accent)] hover:underline"
              >
                Sessions
              </button>
            )}
            <select aria-label="Sort runs" value={sort} onChange={e => setSort(e.target.value as RunSort)}
              className={`${FIELD_EDGE} min-w-0 flex-1 rounded bg-[var(--color-bg-sunken)] px-1.5 py-1 font-mono`}>
              <option value="newest">newest first</option>
              <option value="oldest">oldest first</option>
              <option value="longest">longest first</option>
              <option value="shortest">shortest first</option>
            </select>
          </>
        )}
      >
        {/* Date filter. Tab also stops on a date input's calendar button, where the input
            matches neither :focus nor :focus-visible and the global ring is not drawn:
            draw the ring on :focus-within (#280). */}
        <div className="flex gap-1.5 items-center flex-wrap text-[10px]">
          <label htmlFor="runs-since" className="text-[var(--color-text-faint)]">From</label>
          <input
            id="runs-since"
            type="date"
            value={since}
            onChange={e => setSince(e.target.value)}
            onBlur={endUrlBrowse}
            className={`${FIELD_EDGE} rounded bg-[var(--color-bg-sunken)] px-1 py-0.5 font-mono focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-[var(--color-accent)]`}
          />
          <label htmlFor="runs-until" className="text-[var(--color-text-faint)]">To</label>
          <input
            id="runs-until"
            type="date"
            value={until}
            onChange={e => setUntil(e.target.value)}
            onBlur={endUrlBrowse}
            className={`${FIELD_EDGE} rounded bg-[var(--color-bg-sunken)] px-1 py-0.5 font-mono focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-[var(--color-accent)]`}
          />
          {(since || until) && (
            <button
              onClick={() => { setSince(''); setUntil(''); }}
              className="px-1.5 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] cursor-pointer"
            >
              Clear
            </button>
          )}
        </div>
        {/* E2 — saved views: persist the current filter set as a named preset */}
        <RunsSavedViewsBar
          current={{ search: draft, statusFilter, sort, since, until, filter: filterText, scope: filterScope }}
          onApply={(v) => {
            setDraft(v.search);
            setSearch(v.search);
            setStatusFilter(v.statusFilter);
            setSort(v.sort);
            setSince(v.since);
            setUntil(v.until);
            // Views saved before the filter bar existed carry no filter: clear it.
            applyFilter?.(v.filter ?? '', v.scope ?? 'node');
          }}
        />
      </MoreFilters>
    </header>
  );
}
