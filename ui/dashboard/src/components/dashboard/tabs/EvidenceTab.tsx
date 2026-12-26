import { useState, useEffect, useCallback, useRef } from 'react';
import { api } from '../../../lib/api';
import type { EvidenceSummary } from '../../../lib/api';
import { isRefusal } from '../../../lib/freshness';
import EvidenceList from '../../evidence/EvidenceList';
import EvidenceDetailPanel from '../../evidence/EvidenceDetail';
import RunRecordsPanel from '../../evidence/RunRecordsPanel';
import { RECORDS_ASKED } from '../../../lib/recordsView';
import RunEvidence from '../../evidence/RunEvidence';
import type { InvestigationLinkContext, InvestigationTarget } from '../../../lib/investigationContext';
import type { Tab } from '../Sidebar';
import { ignoreSingleKeyShortcut } from '../../../lib/shortcuts';

interface Props {
  onNavigate?: (tab: Tab) => void;
  /** undefined: the count is not known (a refused read). */
  onCountChange?: (n: number | undefined) => void;
  onInvestigate?: (target: InvestigationTarget, ctx: InvestigationLinkContext) => void;
}

export default function EvidenceTab({ onNavigate, onCountChange, onInvestigate }: Props) {
  const [bundles, setBundles] = useState<EvidenceSummary[]>([]);
  // Bundles on disk. The list holds only the newest ones the server opened.
  const [total, setTotal] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const onCountChangeRef = useRef(onCountChange);
  useEffect(() => { onCountChangeRef.current = onCountChange; }, [onCountChange]);

  const refresh = useCallback(() => {
    setLoading(true);
    setError(null);
    api.listEvidence()
      .then((data) => {
        setBundles(data.bundles);
        setTotal(data.truncated && data.total != null ? data.total : null);
        onCountChangeRef.current?.(data.total ?? data.count);
      })
      .catch((e) => {
        if (isRefusal(e)) {
          setBundles([]);
          setTotal(null);
          onCountChangeRef.current?.(undefined);
        }
        setError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => setLoading(false));
  }, []); // onCountChange intentionally excluded — accessed via ref

  useEffect(() => { refresh(); }, [refresh]);

  // The palette asked for the records of a run: leave an open bundle, which hides them.
  useEffect(() => {
    const leave = () => setSelectedId(null);
    window.addEventListener(RECORDS_ASKED, leave);
    return () => window.removeEventListener(RECORDS_ASKED, leave);
  }, []);

  // 'r' key shortcut to refresh (consistent with other tabs)
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === 'r' && !ignoreSingleKeyShortcut(e)) refresh();
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [refresh]);

  if (selectedId) {
    return (
      <EvidenceDetailPanel
        bundleId={selectedId}
        onBack={() => {
          setSelectedId(null);
          // Back to the row it was opened from, once the list is drawn.
          setTimeout(() => document.getElementById(`evidence-select-${selectedId}`)?.focus(), 0);
        }}
      />
    );
  }

  // The run's own screen does not depend on the bundle list: it stays while that loads or fails.
  let list = (
    <EvidenceList
      bundles={bundles}
      total={total}
      selectedId={selectedId}
      onSelect={setSelectedId}
      onRefresh={refresh}
      onNavigate={onNavigate}
    />
  );
  if (loading && bundles.length === 0) {
    list = <p className="py-6 text-center text-[var(--color-text-faint)] text-sm">Loading evidence bundles…</p>;
  } else if (error) {
    list = (
      <div className="p-4 text-sm space-y-2">
        <p className="text-[var(--color-status-failure)]">Failed to load evidence bundles: {error}</p>
        <button
          onClick={refresh}
          className="text-xs px-2 py-1 rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] transition-colors"
        >
          Retry
        </button>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <RunEvidence onOpenInvestigation={onInvestigate} />
      {list}
      <RunRecordsPanel />
    </div>
  );
}
