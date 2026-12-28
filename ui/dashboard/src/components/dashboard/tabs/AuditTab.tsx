import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { clsx } from 'clsx';
import { api } from '../../../lib/api';
import DataTable, { type Column } from '../../ui/DataTable';
import EmptyState from '../../ui/EmptyState';
import LoadError from '../../ui/LoadError';
import PartNotice from '../../ui/PartNotice';
import { AUDIT_ENTRIES_MAX, appendBounded, isAtCap } from '../../../lib/boundedList';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import { isRefusal } from '../../../lib/freshness';
import { readFailureText } from '../../../lib/capabilityState';
import { useAnswerOrder } from '../../../lib/useOutage';

const PAGE_SIZE = 200;

type AuditEntry = Record<string, unknown>;
type KVData = Record<string, unknown>;

function isKVObject(v: unknown): v is KVData {
  return v !== null && typeof v === 'object' && !Array.isArray(v);
}

function renderValue(v: unknown): string {
  if (Array.isArray(v)) return v.map(String).join(', ');
  if (typeof v === 'object' && v !== null) return JSON.stringify(v);
  return String(v ?? '');
}

/** The command a user could re-run; some actions, such as revoking a token, have none. */
function CliLine({ command }: { command: string }) {
  if (command) return <>$ {command}</>;
  return <span className="italic text-[var(--color-text-faint)]">no CLI command</span>;
}

function KVList({ data, label }: { data: KVData; label: string }) {
  const kvEntries = Object.entries(data);
  if (kvEntries.length === 0) return null;
  return (
    <div className="mt-1.5">
      <span className="text-[10px] font-mono text-[var(--color-text-faint)] uppercase tracking-wider">{label}</span>
      <dl className="mt-0.5 grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5">
        {kvEntries.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-[10px] font-mono text-[var(--color-text-faint)] shrink-0 whitespace-nowrap">{k}:</dt>
            <dd className="text-[10px] font-mono text-[var(--color-text-muted)] break-all min-w-0">{renderValue(v)}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

export default function AuditTab({
  refreshTick,
  onCountChange,
}: {
  refreshTick: number;
  /** undefined: the count is not known (a refused read). */
  onCountChange?: (n: number | undefined) => void;
}) {
  const [entries, setEntries] = useState<AuditEntry[] | null>(null);
  const [nextCursor, setNextCursor] = useState<number | null>(null);
  // Older entries exist beyond those loaded. Unlike the cursor it outlives the start of
  // a reload and a failed one, so the entries kept on screen are not read as the whole log.
  const [older, setOlder] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState('');
  const [resultFilter, setResultFilter] = useState<'all' | 'ok' | 'error' | 'orphaned'>('all');
  const [actionFilter, setActionFilter] = useState('all');
  // Server-side filtering narrows `entries` to one action, so the dropdown
  // options are accumulated across fetches instead of derived per page.
  const [knownActions, setKnownActions] = useState<string[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const onCountChangeRef = useRef(onCountChange);
  useEffect(() => { onCountChangeRef.current = onCountChange; }, [onCountChange]);

  const mergeKnownActions = useCallback((page: AuditEntry[]) => {
    setKnownActions(prev => {
      const next = new Set(prev);
      for (const e of page) {
        const a = String(e.action ?? '');
        if (a) next.add(a);
      }
      return next.size === prev.length ? prev : Array.from(next).sort();
    });
  }, []);

  // One order for reloads and further pages: an answer to a request sent before a refusal is dropped.
  const inOrder = useAnswerOrder();
  const failed = useCallback((e: unknown) => {
    setError(readFailureText(e));
    // What was shown before may no longer be read, so it goes, with what was made of it.
    if (!isRefusal(e)) return;
    setEntries(null);
    setNextCursor(null);
    setOlder(false);
    setKnownActions([]);
    setSelectedId(null);
    onCountChangeRef.current?.(undefined);
  }, []);

  const refresh = useCallback(() => {
    const take = inOrder();
    setError(null);
    setNextCursor(null);
    setSelectedId(null);
    api.audit(PAGE_SIZE, { action: actionFilter !== 'all' ? actionFilter : undefined })
      .then((r) => {
        if (!take()) return;
        setError(null);
        setEntries(r.entries);
        setNextCursor(r.next_cursor);
        setOlder(r.next_cursor != null);
        mergeKnownActions(r.entries);
        // An empty page with older entries left (the server's byte budget) counts nothing.
        onCountChangeRef.current?.(r.entries.length === 0 && r.next_cursor != null ? undefined : r.count);
      })
      .catch((e: unknown) => { if (take()) failed(e); });
  }, [actionFilter, mergeKnownActions, inOrder, failed]); // onCountChange intentionally excluded — accessed via ref

  useEffect(() => { refresh(); }, [refresh, refreshTick]);

  // Bounded (AUDIT_ENTRIES_MAX): at the cap Load more stops and the tab says so.
  const capped = isAtCap(entries, AUDIT_ENTRIES_MAX);

  const loadMore = useCallback(() => {
    if (nextCursor == null || loadingMore || capped) return;
    const take = inOrder();
    setLoadingMore(true);
    api.audit(PAGE_SIZE, { cursor: nextCursor, action: actionFilter !== 'all' ? actionFilter : undefined })
      .then((r) => {
        if (!take()) return;
        setError(null);
        setEntries(prev => appendBounded(prev, r.entries, AUDIT_ENTRIES_MAX).items);
        setNextCursor(r.next_cursor);
        setOlder(r.next_cursor != null);
        mergeKnownActions(r.entries);
      })
      .catch((e: unknown) => { if (take()) failed(e); })
      .finally(() => setLoadingMore(false));
  }, [nextCursor, loadingMore, capped, actionFilter, mergeKnownActions, inOrder, failed]);

  const availableActions = useMemo(
    // The chosen action stays an option after a refusal took the names read from the log.
    () => ['all', ...new Set([...knownActions, ...(actionFilter === 'all' ? [] : [actionFilter])])],
    [knownActions, actionFilter],
  );

  // Collect run_ids that have a matching done or interrupted event (over all loaded entries)
  const completedRunIds = useMemo(() => {
    const ids = new Set<string>();
    for (const e of entries ?? []) {
      const action = String(e.action ?? '');
      if (action.endsWith('_mission_done') || action.endsWith('_mission_interrupted')) {
        const args = isKVObject(e.args) ? e.args : null;
        if (typeof args?.run_id === 'string') ids.add(args.run_id);
      }
    }
    return ids;
  }, [entries]);

  const isOrphaned = useCallback((e: AuditEntry): boolean => {
    const action = String(e.action ?? '');
    const args = isKVObject(e.args) ? e.args : null;
    const runId = typeof args?.run_id === 'string' ? args.run_id : null;
    return action.endsWith('_mission_start') && runId !== null && !completedRunIds.has(runId);
  }, [completedRunIds]);

  const visibleEntries = useMemo(() => (entries ?? []).filter(e => {
    const result = String(e.result ?? '?');
    if (resultFilter === 'ok' && result !== 'ok') return false;
    if (resultFilter === 'error' && result === 'ok') return false;
    if (resultFilter === 'orphaned' && !isOrphaned(e)) return false;
    const q = search.trim().toLowerCase();
    if (!q) return true;
    return String(e.action ?? '').toLowerCase().includes(q)
      || String(e.cli_equivalent ?? '').toLowerCase().includes(q);
  }), [entries, resultFilter, search, isOrphaned]);

  const selected = useMemo(
    () => visibleEntries.find(e => String(e.audit_id ?? '') === selectedId) ?? null,
    [visibleEntries, selectedId],
  );

  const columns = useMemo<Column<AuditEntry>[]>(() => [
    { key: 'action', header: 'Action', className: 'flex-1', sortValue: (e) => String(e.action ?? ''),
      render: (e) => {
        const result = String(e.result ?? '?');
        const okay = result === 'ok';
        const orphaned = isOrphaned(e);
        const dotColor = orphaned
          ? 'bg-[var(--color-status-pending)]'
          : okay
          ? 'bg-[var(--color-status-success)]'
          : 'bg-[var(--color-status-failure)]';
        return (
          <span className="flex items-center gap-2 min-w-0">
            <span className={clsx('w-2 h-2 rounded-full shrink-0', dotColor)} aria-hidden="true" />
            <code className="font-mono truncate text-[var(--color-text)]" title={String(e.action ?? '?')}>{String(e.action ?? '?')}</code>
            {!okay && (
              <span className="border border-[var(--color-status-failure)] text-[var(--color-status-failure)] px-1.5 py-0.5 rounded text-[10px] font-medium uppercase tracking-wider shrink-0">
                {result}
              </span>
            )}
            {orphaned && (
              <span className="border border-[var(--color-status-pending)] text-[var(--color-status-pending)] px-1.5 py-0.5 rounded text-[10px] font-medium uppercase tracking-wider shrink-0">
                never completed
              </span>
            )}
          </span>
        );
      } },
    { key: 'cli_equivalent', header: 'CLI equivalent', className: 'flex-1', sortValue: (e) => String(e.cli_equivalent ?? ''),
      render: (e) => (
        <span className="font-mono text-[var(--color-text-muted)] truncate" title={String(e.cli_equivalent ?? '')}><CliLine command={String(e.cli_equivalent ?? '')} /></span>
      ) },
    { key: 'ts', header: 'Timestamp', className: 'w-48', sortValue: (e) => String(e.ts ?? ''),
      render: (e) => <span className="text-[10px] font-mono text-[var(--color-text-faint)] truncate">{String(e.ts ?? '')}</span> },
    { key: 'actor_token_fp', header: 'Actor', className: 'w-24',
      render: (e) => <code className="text-[10px] font-mono text-[var(--color-text-faint)] truncate" title={String(e.actor_token_fp ?? '')}>fp:{String(e.actor_token_fp ?? '')}</code> },
  ], [isOrphaned]);

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between text-xs">
        <p className="text-[var(--color-text-muted)]">
          {entries && `${visibleEntries.length}${visibleEntries.length !== entries.length ? ` / ${entries.length}` : ''} `}
          {entries && visibleEntries.length === 1 ? 'audit entry' : 'audit entries'}{entries && older ? ' loaded' : ''} · newest first ·
          <span className="font-mono ml-2 text-[10px] text-[var(--color-text-faint)]">
            file: $NOVAFABRIC_HOME/dashboard-audit.jsonl
          </span>
        </p>
        <button onClick={refresh} className="text-[var(--color-text-muted)] hover:text-[var(--color-text)]">
          refresh
        </button>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <input
          aria-label="Search audit entries by action or CLI equivalent"
          type="search"
          value={search}
          onChange={e => setSearch(e.target.value)}
          placeholder="Search action or CLI equivalent…"
          className={`${FIELD_EDGE} flex-1 min-w-48 text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`}
        />
        <select
          aria-label="Filter audit entries by action"
          value={actionFilter}
          onChange={e => setActionFilter(e.target.value)}
          className={`${FIELD_EDGE} px-2 py-1 rounded bg-[var(--color-bg)] text-xs text-[var(--color-text-muted)] focus:outline-none`}
        >
          {availableActions.map(a => (
            <option key={a} value={a}>{a === 'all' ? 'All actions' : a}</option>
          ))}
        </select>
        <select
          aria-label="Filter audit entries by result"
          value={resultFilter}
          onChange={e => setResultFilter(e.target.value as typeof resultFilter)}
          className={`${FIELD_EDGE} rounded bg-[var(--color-bg-sunken)] px-1.5 py-1.5 font-mono text-xs`}
        >
          <option value="all">all results</option>
          <option value="ok">ok only</option>
          <option value="error">errors only</option>
          <option value="orphaned">orphaned runs</option>
        </select>
      </div>

      {error && (
        <LoadError
          what="the audit log"
          error={error}
          stale={entries !== null}
          note={entries && 'The entries below are from the last successful load.'}
          onRetry={refresh}
          variant={entries ? 'inline' : 'bordered'}
        />
      )}
      {(entries || !error) && <DataTable<AuditEntry>
        columns={columns}
        rows={visibleEntries}
        rowKey={(e, i) => String(e.audit_id ?? i)}
        loading={!entries}
        minWidth={760}
        onRowClick={(e) => {
          const id = String(e.audit_id ?? '');
          setSelectedId(prev => (prev === id ? null : id));
        }}
        empty={
          older ? (
            <PartNotice role="note" testId="audit-part" shown="Partial:">
              {entries?.length === 0
                ? 'no entry in the part of the log read so far; older entries were not read.'
                : 'no loaded entry matches the current filter; older entries were not searched.'}
            </PartNotice>
          ) : entries && entries.length === 0 ? (
            <EmptyState
              icon="◎"
              message="No audit entries yet."
              hint="Mutations from the dashboard (register, eval, evidence export) will appear here."
            />
          ) : (
            <EmptyState message="No entries match the current filter." variant="inline" />
          )
        }
      />}

      {selected && (
        <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] px-4 py-3">
          <div className="flex items-baseline gap-2 flex-wrap">
            <code className="font-mono text-sm text-[var(--color-text)]">{String(selected.action ?? '?')}</code>
            <span className="text-[10px] text-[var(--color-text-faint)] font-mono">{String(selected.ts ?? '')}</span>
            <code className="text-[10px] text-[var(--color-text-faint)] font-mono ml-auto min-w-0 break-all">
              fp:{String(selected.actor_token_fp ?? '')}
            </code>
          </div>
          <p className="text-xs text-[var(--color-text-muted)] mt-0.5 font-mono break-all">
            <CliLine command={String(selected.cli_equivalent ?? '')} />
          </p>
          {!!selected.error && (
            <p className="text-xs text-[var(--color-status-failure)] mt-1 font-mono break-all">
              {String(selected.error)}
            </p>
          )}
          {isKVObject(selected.args) && <KVList data={selected.args} label="args" />}
          {isKVObject(selected.extra) && <KVList data={selected.extra} label="extra" />}
        </div>
      )}

      {/* Load more (byte-offset cursor pagination — ADR-0199) */}
      {nextCursor != null && capped && (
        <p role="note" className="text-[10px] text-[var(--color-text-muted)]">
          Showing the latest {AUDIT_ENTRIES_MAX.toLocaleString()} entries (display limit). Pick an action
          filter to reach older entries of that kind; the full log is the file named above.
        </p>
      )}
      {nextCursor != null && !capped && (
        <button
          onClick={loadMore}
          disabled={loadingMore}
          className="w-full px-2 py-1.5 text-[10px] rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-accent)] disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
        >
          {loadingMore ? 'Loading…' : 'Load more'}
        </button>
      )}
    </div>
  );
}
