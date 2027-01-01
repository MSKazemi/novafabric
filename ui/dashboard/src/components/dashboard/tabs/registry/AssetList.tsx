/**
 * Virtualized lifecycle action table (BL-5) + bulk-promote bar + the honest
 * truncation footer.
 *
 * Extracted verbatim from the former RegistryTab monolith — behavior frozen —
 * except the hand-rolled "Load more" row, which now renders through the
 * shared ADR-0199 `TruncationNotice` fed by the server's offset/limit `total`.
 * Rows carry checkboxes, sparklines, and status-conditional action clusters,
 * so the tab keeps its own `useVirtualizer` rather than adopting `DataTable`.
 */
import { useRef } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import type { AssetSummary } from '../../../../lib/api';
import EvalSparkline, { type EvalHistoryEntry } from '../../EvalSparkline';
import TruncationNotice from '../../../ui/TruncationNotice';
import OperationStatus from '../../../ui/OperationStatus';
import { loadFailureHeadline } from '../../../../lib/loadFailure';
import { writeResumeItem } from '../HomeTab';
import { StatusBadge } from './lifecycle';
import { ActionGateNotes, useActionAvailability } from '../../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';

export interface AssetListProps {
  visibleAssets: AssetSummary[];
  /** Assets loaded from the server so far (pre client-side filter). */
  loadedCount: number;
  totalAssets: number;
  selectedIds: Set<string>;
  setSelectedIds: React.Dispatch<React.SetStateAction<Set<string>>>;
  sparklineHistory: Record<string, EvalHistoryEntry[]>;
  /** Why an asset's trend could not be read; a blank cell means no evaluations. */
  sparklineErrors: Record<string, string>;
  onRetrySparkline: (assetId: string) => void;
  rowRefCallback: (el: HTMLTableCellElement | null, assetId: string) => void;
  versionsByName: Record<string, string[]>;
  onEval: (a: AssetSummary) => void;
  onPromote: (a: AssetSummary) => void;
  onCompareOpen: (assetName: string) => void;
  onRollback: (a: AssetSummary) => void;
  onApprovalOpen: (a: AssetSummary) => void;
  onUnregister: (a: AssetSummary) => void;
  bulkBusy: boolean;
  onBulkPromote: () => void;
  hasMore: boolean;
  /** The loaded list hit its display limit (`useAssetsPage().capped`). */
  capped?: boolean;
  loadingMore: boolean;
  loadMore: () => void;
}

export default function AssetList({
  visibleAssets,
  loadedCount,
  totalAssets,
  selectedIds,
  setSelectedIds,
  sparklineHistory,
  sparklineErrors,
  onRetrySparkline,
  rowRefCallback,
  versionsByName,
  onEval,
  onPromote,
  onCompareOpen,
  onRollback,
  onApprovalOpen,
  onUnregister,
  bulkBusy,
  onBulkPromote,
  hasMore,
  capped = false,
  loadingMore,
  loadMore,
}: AssetListProps) {
  const promoteGate = useActionAvailability(FEATURE_CAPABILITY.assetPromote);
  const evalGate = useActionAvailability(FEATURE_CAPABILITY.assetEval);
  const rollbackGate = useActionAvailability(FEATURE_CAPABILITY.assetRollback);
  const deleteGate = useActionAvailability(FEATURE_CAPABILITY.assetDelete);

  // Virtual scroll — BL-5: collapse DOM at 10K rows
  const tableContainerRef = useRef<HTMLDivElement>(null);
  const rowVirtualizer = useVirtualizer({
    count: visibleAssets.length,
    getScrollElement: () => tableContainerRef.current,
    estimateSize: () => 40,
    overscan: 10,
  });

  return (
    <>
      <ActionGateNotes gates={[promoteGate, evalGate, rollbackGate, deleteGate]} />
      {/* Lifecycle action table — BL-5: virtual scroll to collapse DOM at 10K rows */}
      {visibleAssets.length > 0 && (
        <div className="relative rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] overflow-x-auto">
          {/* One table, so a screen reader knows each cell's column. The column names stay
              above the rows while they scroll; a narrow screen scrolls both sideways. */}
          <div
            ref={tableContainerRef}
            className="min-w-[800px]"
            style={{ overflowY: 'auto', maxHeight: 600 }}
          >
          <table className="w-full text-xs" style={{ display: 'block' }}>
            <thead
              className="border-b border-[var(--color-border)] bg-[var(--color-bg-sunken)]"
              style={{ display: 'table', width: '100%', tableLayout: 'fixed', position: 'sticky', top: 0, zIndex: 1 }}
            >
              <tr>
                <th className="w-8 px-2">
                  <input
                    aria-label="Select all visible assets"
                    type="checkbox"
                    checked={visibleAssets.length > 0 && visibleAssets.every(a => selectedIds.has(a.id))}
                    onChange={e => {
                      if (e.target.checked) setSelectedIds(new Set(visibleAssets.map(a => a.id)));
                      else setSelectedIds(new Set());
                    }}
                    className="accent-[var(--color-accent)]"
                  />
                </th>
                <th className="text-left px-4 py-2 text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-medium">Asset</th>
                <th className="text-left px-3 py-2 text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-medium w-20">Type</th>
                <th className="text-left px-3 py-2 text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-medium w-32">Status</th>
                <th className="text-left px-3 py-2 text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-medium w-24">Trend</th>
                <th className="text-right px-4 py-2 text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-medium w-80">Actions</th>
              </tr>
            </thead>
              <tbody style={{ display: 'block', position: 'relative', height: rowVirtualizer.getTotalSize() }}>
                {rowVirtualizer.getVirtualItems().map(virtualRow => {
                  const a = visibleAssets[virtualRow.index];
                  if (!a) return null;
                  return (
                    <tr
                      key={a.id}
                      data-index={virtualRow.index}
                      ref={rowVirtualizer.measureElement}
                      style={{ display: 'table', width: '100%', tableLayout: 'fixed', position: 'absolute', top: 0, left: 0, transform: `translateY(${virtualRow.start}px)` }}
                      className="hover:bg-[var(--color-bg-sunken)] transition-colors border-b border-[var(--color-border)]"
                    >
                      <td className="px-2 w-8">
                        <input
                          aria-label={`Select ${a.name} ${a.version}`}
                          type="checkbox"
                          checked={selectedIds.has(a.id)}
                          onChange={e => {
                            const next = new Set(selectedIds);
                            if (e.target.checked) next.add(a.id); else next.delete(a.id);
                            setSelectedIds(next);
                          }}
                          className="accent-[var(--color-accent)]"
                        />
                      </td>
                      <td className="px-4 py-2.5 font-mono">
                        <span className="text-[var(--color-text)]">{a.name}</span>
                        <span className="text-[var(--color-text-faint)]">@{a.version}</span>
                      </td>
                      <td className="w-20 px-3 py-2.5 text-[var(--color-text-muted)] font-mono text-[10px]">{a.asset_type}</td>
                      <td className="w-32 px-3 py-2.5">
                        <StatusBadge status={a.status} />
                      </td>
                      <td
                        className="w-24 px-3 py-2.5"
                        ref={(el) => rowRefCallback(el, a.id)}
                      >
                        <EvalSparkline history={sparklineHistory[a.id] ?? []} maxBars={10} />
                        {sparklineErrors[a.id] !== undefined && (
                          <button
                            type="button"
                            onClick={() => onRetrySparkline(a.id)}
                            title={`${loadFailureHeadline('the eval history', sparklineErrors[a.id])}: ${sparklineErrors[a.id]}`}
                            // Starts with the text the button shows (speech input finds it by that).
                            aria-label={`${sparklineHistory[a.id] ? 'not current, retry' : 'unknown, retry'}: eval trend of ${a.name}. ${sparklineErrors[a.id]}`}
                            className="text-[10px] underline text-[var(--color-status-failure)]"
                          >
                            {sparklineHistory[a.id] ? 'not current, retry' : 'unknown, retry'}
                          </button>
                        )}
                      </td>
                      <td className="w-80 px-4 py-2.5 text-right">
                        <div className="inline-flex items-center gap-1 whitespace-nowrap">
                          <button
                            onClick={() => {
                              onEval(a);
                              writeResumeItem({
                                tab: 'registry',
                                label: `Registry · ${a.name}@${a.version}`,
                                meta: `${a.status} · ${a.asset_type}`,
                                icon: '◈',
                              });
                            }}
                            disabled={!evalGate.enabled}
                            title="Run eval suites"
                            className="px-2 py-1 rounded border border-[var(--color-border)] hover:border-[var(--color-border-strong)] hover:text-[var(--color-text)] text-[var(--color-text-muted)] text-[10px] uppercase tracking-wider font-medium transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                          >eval</button>
                          <button
                            onClick={() => onPromote(a)}
                            // Nothing follows archived: the server refuses every move out of it.
                            disabled={!promoteGate.enabled || a.status === 'archived'}
                            title={a.status === 'archived' ? 'Archived is final: it cannot be promoted' : 'Promote to next lifecycle stage'}
                            className="px-2 py-1 rounded border border-[var(--color-accent)] hover:text-[var(--color-accent)] text-[var(--color-text-muted)] text-[10px] uppercase tracking-wider font-medium transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                          >promote →</button>
                          {(versionsByName[a.name]?.length ?? 0) >= 2 && (
                            <button
                              onClick={() => onCompareOpen(a.name)}
                              title="Compare two versions of this asset"
                              className="px-2 py-1 rounded border border-[var(--color-border)] hover:border-[var(--color-border-strong)] hover:text-[var(--color-text)] text-[var(--color-text-muted)] text-[10px] uppercase tracking-wider font-medium transition-colors"
                            >compare…</button>
                          )}
                          {a.status === 'production' && (
                            <button
                              onClick={() => onRollback(a)}
                              disabled={!rollbackGate.enabled}
                              title="Roll back to previous production version"
                              className="px-2 py-1 rounded border border-[var(--color-border)] hover:border-[var(--color-status-failure)] hover:text-[var(--color-status-failure)] text-[var(--color-text-muted)] text-[10px] uppercase tracking-wider font-medium transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                            >rollback</button>
                          )}
                          {(a.status === 'staging' || a.status === 'pending_approval') && (
                            <button
                              onClick={() => onApprovalOpen(a)}
                              title="View and record approvals"
                              className="px-2 py-1 rounded border border-[var(--color-border)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] text-[var(--color-text-muted)] text-[10px] uppercase tracking-wider font-medium transition-colors"
                            >approve…</button>
                          )}
                          {(a.status === 'development' || a.status === 'archived') && (
                            <button
                              onClick={() => onUnregister(a)}
                              disabled={!deleteGate.enabled}
                              title="Permanently remove this asset from the registry"
                              className="px-2 py-1 rounded border border-[var(--color-border)] hover:border-[var(--color-status-failure)] hover:text-[var(--color-status-failure)] text-[var(--color-text-muted)] text-[10px] uppercase tracking-wider font-medium transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                            >delete</button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
          </table>
          </div>
        </div>
      )}

      {/* Honest truncation + offset load-more (ADR-0199) — rendered even when
          a client-side filter empties the visible rows, matching the old
          always-present "Load more" row. */}
      <TruncationNotice
        shown={loadedCount}
        total={totalAssets}
        hasMore={hasMore}
        loadingMore={loadingMore}
        onLoadMore={loadMore}
        capped={capped}
        hint={capped ? 'use `nova list` for the full registry' : undefined}
      />

      {/* Outside the bar: the bar goes away with the selection. */}
      <OperationStatus busy={bulkBusy} name="Bulk promotion" />
      {selectedIds.size > 0 && (
        <div className="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 flex items-center gap-3 rounded-full border border-[var(--color-border)] bg-[var(--color-bg-raised)] px-4 py-2 shadow-lg text-sm">
          <span className="text-[var(--color-text-muted)] text-xs">{selectedIds.size} selected</span>
          <button
            disabled={bulkBusy || !promoteGate.enabled}
            onClick={onBulkPromote}
            className="px-3 py-1 rounded-full bg-[var(--color-accent)] text-[var(--color-accent-fg)] text-xs font-medium hover:opacity-90 disabled:opacity-50"
          >
            {bulkBusy ? 'Promoting…' : `Promote ${selectedIds.size}`}
          </button>
          <button
            onClick={() => setSelectedIds(new Set())}
            className="text-[var(--color-text-faint)] hover:text-[var(--color-text)] text-xs"
          >Deselect all</button>
        </div>
      )}
    </>
  );
}
