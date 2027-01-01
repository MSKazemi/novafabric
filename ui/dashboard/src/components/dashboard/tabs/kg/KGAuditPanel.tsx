// KG audit health check (nova kg audit). Extracted verbatim from KGTab.tsx
// (dashboard-modernization split).
import { useCallback, useState } from 'react';
import { clsx } from 'clsx';
import { api, type KgAudit } from '../../../../lib/api';
import OperationStatus from '@/components/ui/OperationStatus';

const sum = (values: Array<number | undefined>): number | null =>
  values.length === 0 ? null : values.reduce<number>((total, v) => total + (v ?? 0), 0);

const tableCounts = (audit: KgAudit, prefix: 'node_' | 'edge_'): number | null =>
  sum(Object.entries(audit)
    .filter(([key]) => key.startsWith(prefix) && key.endsWith('_count'))
    .map(([, value]) => value as number));

export default function KGAuditPanel() {
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<KgAudit | null>(null);

  const handleAudit = useCallback(async () => {
    setLoading(true);
    setResult(null);
    try {
      setResult(await api.kgAudit());
    } catch (e) {
      setResult({ ok: false, error: (e as Error).message });
    } finally {
      setLoading(false);
    }
  }, []);

  // A graph that could not be read answers `ok: true` with `store_health: "error"` and no issues.
  const read = result?.ok === true && result.store_health === 'ok';
  // A graph with no node has no issue either, and nothing was checked.
  const empty = read && tableCounts(result, 'node_') === 0;
  const clean = read && !empty && result.issues?.length === 0;
  const zeroCall = sum(Object.values(result?.zero_call_count_edges ?? {}));

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div>
        <h3 className="text-xs font-semibold text-[var(--color-text)]">KG Audit</h3>
        <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
          nova kg audit — health check: zero-call edges, store health
        </p>
      </div>
      <button
        onClick={handleAudit}
        disabled={loading}
        className={clsx(
          'text-xs font-mono px-4 py-1.5 rounded border transition-colors',
          loading
            ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
            : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
        )}
      >
        {loading ? 'auditing…' : 'Run Audit'}
      </button>
      <OperationStatus busy={loading} name="Knowledge graph audit" done={result ? (!result.ok ? 'Knowledge graph audit failed.' : result.store_health === 'ok' || 'Knowledge graph audit: the graph could not be read.') : null} />
      {result && (
        <div className={clsx(
          'rounded px-3 py-2 text-xs font-mono space-y-1',
          clean
            ? 'bg-[color-mix(in_oklab,var(--color-status-success)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-success)_25%,transparent)]'
            : read
              ? 'bg-[color-mix(in_oklab,var(--color-status-pending)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-pending)_25%,transparent)]'
              : 'bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-failure)_25%,transparent)]',
        )}>
          {read ? (
            <>
              <div>Health: <span className="text-[var(--color-status-success)]">{result.store_health}</span></div>
              <div>Nodes: {tableCounts(result, 'node_') ?? '—'} | Edges: {tableCounts(result, 'edge_') ?? '—'}</div>
              <div>Zero-call: {zeroCall ?? '—'}</div>
              {empty
                ? <div className="text-[var(--color-status-pending)]">The graph holds no node: there was nothing to check</div>
                : clean
                ? <div className="text-[var(--color-status-success)]">✓ No issues found</div>
                : <div className="text-[var(--color-status-pending)]">Issues: {result.issues?.join('; ') ?? 'unknown'}</div>
              }
            </>
          ) : (
            <span className="text-[var(--color-status-failure)]">✗ Audit failed: {result.error ?? result.store_health ?? 'no reason given'}</span>
          )}
        </div>
      )}
    </section>
  );
}
