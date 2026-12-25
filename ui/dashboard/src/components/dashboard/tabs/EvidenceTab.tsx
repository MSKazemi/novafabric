import { useState, useEffect, useCallback, useRef } from 'react';
import { api } from '../../../lib/api';
import type { EvidenceSummary } from '../../../lib/api';
import { isRefusal } from '../../../lib/freshness';
import EvidenceList from '../../evidence/EvidenceList';
import EvidenceDetailPanel from '../../evidence/EvidenceDetail';
import RunRecordsPanel from '../../evidence/RunRecordsPanel';
import type { Tab } from '../Sidebar';
import ActionButton from '../../ui/ActionButton';
import { useMutation } from '../../../lib/useMutation';
import { ignoreSingleKeyShortcut } from '../../../lib/shortcuts';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import ActionGateNote, { useActionAvailability } from '../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../lib/featureGate';

/** Audit-grade evidence assertions (nova evidence, ADR-0087). */
function AssertionsPanel() {
  const [runId, setRunId] = useState('');
  // Each answer keeps the run it was asked for: it shows only while that run id is in the field,
  // so neither an earlier nor a late answer can stand under another run.
  const completeness = useMutation(
    async (asked: string) => ({ ...await api.evidenceCompleteness(asked), asked }), { silentSuccess: true },
  );
  const bind = useMutation(
    async (asked: string) => ({ ...await api.evidenceBind(asked), asked }), { silentSuccess: true },
  );
  const bindGate = useActionAvailability(FEATURE_CAPABILITY.evidenceBind);
  const rid = runId.trim();
  const assertion = completeness.result?.asked === rid ? completeness.result.assertion : undefined;
  const bound = bind.result?.asked === rid && bind.result.ok ? bind.result : null;
  return (
    <div className="rounded border border-[var(--color-border)] p-4 space-y-2">
      <h2 className="text-sm font-medium text-[var(--color-text)]">Evidence assertions <span className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)]">ADR-0087 · experimental</span></h2>
      <p className="text-xs text-[var(--color-text-muted)]">Compute a completeness assertion or criterion-evidence bindings for a capture.</p>
      <div className="flex flex-wrap items-end gap-2">
        <label className="flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]">
          Run ID
          <input value={runId} onChange={(e) => setRunId(e.target.value)} placeholder="01JABC…" className={`${FIELD_EDGE} w-56 px-2 py-1 text-xs font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]`} />
        </label>
        <ActionButton onClick={() => completeness.run(rid)} pending={completeness.pending} disabled={!rid} variant="primary">Completeness</ActionButton>
        <ActionButton onClick={() => bind.run(rid)} pending={bind.pending} disabled={!rid || !bindGate.enabled}>Bind (NIST AI RMF)</ActionButton>
      </div>
      <ActionGateNote availability={bindGate} />
      {assertion && (
        <div className="space-y-1 text-xs text-[var(--color-text-muted)]">
        <p>Completeness of run <code className="font-mono break-all">{rid}</code></p>
        <pre className="whitespace-pre-wrap font-mono text-[10px] text-[var(--color-text-muted)] bg-[var(--color-bg-sunken)] rounded p-2 max-h-48 overflow-auto">{JSON.stringify(assertion, null, 2)}</pre>
        </div>
      )}
      {bound && (
        <div className="text-xs text-[var(--color-text-muted)]">
          {bound.count} bindings against <code className="font-mono">{bound.profile}</code> for run <code className="font-mono break-all">{rid}</code>
        </div>
      )}
    </div>
  );
}

interface Props {
  onNavigate?: (tab: Tab) => void;
  /** undefined: the count is not known (a refused read). */
  onCountChange?: (n: number | undefined) => void;
}

export default function EvidenceTab({ onNavigate, onCountChange }: Props) {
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

  // 'r' key shortcut to refresh (consistent with other tabs)
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === 'r' && !ignoreSingleKeyShortcut(e)) refresh();
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [refresh]);

  if (loading && bundles.length === 0) {
    return (
      <div className="flex items-center justify-center h-full text-[var(--color-text-faint)] text-sm">
        Loading evidence bundles…
      </div>
    );
  }

  if (error) {
    return (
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

  return (
    <div className="space-y-4">
      <EvidenceList
        bundles={bundles}
        total={total}
        selectedId={selectedId}
        onSelect={setSelectedId}
        onRefresh={refresh}
        onNavigate={onNavigate}
      />
      <AssertionsPanel />
      <RunRecordsPanel />
    </div>
  );
}
