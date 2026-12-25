// DD-7: Object Store Browser Card. Extracted verbatim from InfraTab.tsx
// (dashboard-modernization split).
import { useEffect, useState } from 'react';
import { api, ServeApiError } from '../../../../lib/api';
import { OBJECT_STORE_LIMIT } from '../../../../lib/metricLimits';
import { CHAIN_WRITER, chainWarnings, emptyChainText, type ManifestChain } from '../../../../lib/manifestChain';
import { CliRefRow } from '../admin/helpers';
import LoadError from '../../../ui/LoadError';
import { BADGE_COLOR, StatRow } from './badges';
import { DataStateBadge } from '../../triage/StateBadge';
import { useAnswerOrder, useOutage } from '../../../../lib/useOutage';
import { isRefusal } from '../../../../lib/freshness';

type StorageStats = Awaited<ReturnType<typeof api.storageStats>>;

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

export default function ObjectStoreCard({ serverReachable = true }: { serverReachable?: boolean } = {}) {
  const [stats, setStats] = useState<StorageStats | null>(null);
  const [chain, setChain] = useState<ManifestChain | null>(null);
  const [chainRefused, setChainRefused] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const inOrder = useAnswerOrder();
  const doFetch = () => {
    const take = inOrder();
    setLoading(true);
    // Too many chain reads at once (429) refuses the chain alone: the statistics still
    // show, and so do the entries read before.
    const chainOrRefusal = api.storageManifestChain(20).catch((e: unknown) => {
      if (e instanceof ServeApiError && e.status === 429) return e;
      throw e;
    });
    Promise.all([
      api.storageStats(),
      chainOrRefusal,
    ])
      .then(([s, c]) => {
        if (!take()) return;
        outage.answered();
        setStats(s);
        if (c instanceof ServeApiError) {
          setChainRefused(c.message);
        } else {
          setChain(c);
          setChainRefused(null);
        }
        setError(null);
      })
      .catch((e: unknown) => {
        if (!take()) return;
        // A refusal (403): what was shown before may no longer be read, so it goes.
        if (isRefusal(e)) {
          setStats(null);
          setChain(null);
        }
        setError(e);
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    doFetch();
  }, []);
  const outage = useOutage(serverReachable, doFetch);
  const stale = stats !== null && (error != null || outage.outdated);

  return (
    <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 flex-wrap">
            <h3 className="text-sm font-semibold text-[var(--color-text)]">Object Capsule Store</h3>
            {stale ? (
              <DataStateBadge state="stale" />
            ) : stats !== null && (
              <span className={`text-2xs uppercase tracking-wider px-1.5 py-0.5 rounded border font-medium ${BADGE_COLOR['partial']}`}>
                live
              </span>
            )}
          </div>
          <div className="text-[10px] text-[var(--color-text-faint)] mt-0.5 font-mono">Phase 4 — v0.12</div>
        </div>
        <button
          onClick={doFetch}
          disabled={loading}
          className="shrink-0 text-[10px] px-2 py-1 rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:bg-[var(--color-bg-sunken)] disabled:opacity-50"
        >
          {loading ? 'Loading…' : 'Refresh'}
        </button>
      </div>

      <p className="text-xs text-[var(--color-text-muted)] leading-relaxed">
        Content-addressable capsule storage with manifest chain (Iceberg-style), checkpoint compaction, NovaSeal write contract, and WORM backend adapters (S3/MinIO/Ceph/Azure/GCS) — ADR-0047, 0048, 0049.
      </p>

      <div>
        <div className="text-[10px] font-medium uppercase tracking-wider text-[var(--color-text-faint)] mb-1.5">Shipped</div>
        <ul className="space-y-0.5">
          {[
            'put_capsule p99 ≤ 350ms; 100K rebuild in 0.77s',
            'WORM conformance suite (10/10): nova-worm-test CLI + signed JSON attestation',
            'Local WAL + S3/MinIO/Ceph/Azure adapters; GCS stub',
            'Manifest chain rebuild test passes',
          ].map((s, i) => (
            <li key={i} className="flex items-start gap-1.5 text-[11px] text-[var(--color-text-muted)]">
              <span className="shrink-0 mt-px text-[var(--color-status-success)]">✓</span>
              {s}
            </li>
          ))}
        </ul>
      </div>

      {/* Live storage stats */}
      <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2.5 space-y-2">
        <div className="text-[10px] font-medium uppercase tracking-wider text-[var(--color-text-faint)]">Storage Stats</div>

        {error != null && <LoadError what="the object store" error={error} cli="nova storage inspect" />}

        {stats === null ? (
          error != null ? null : <p className="text-[11px] text-[var(--color-text-faint)]">Loading…</p>
        ) : !stats.configured ? (
          <div className="space-y-1.5">
            <div className="flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-full bg-[var(--color-status-pending)]" />
              <span className="text-[11px] text-[var(--color-status-pending)] font-medium">Local folder store: not configured.</span>
            </div>
            <p className="text-[11px] text-[var(--color-text-faint)]">
              These statistics total chunk files in <code className="font-mono text-[10px]">$NOVAFABRIC_HOME/object_store</code> on
              the server, which NovaFabric does not write. Setting <code className="font-mono text-[10px]">NOVA_OBJECT_STORE_PATH</code> or{' '}
              <code className="font-mono text-[10px]">NOVA_S3_BUCKET</code> marks them configured and stores nothing.
            </p>
          </div>
        ) : (
          <div className="grid grid-cols-2 gap-x-4 gap-y-1.5">
            <StatRow label="Backend" value={stats.backend_type} />
            <StatRow label="Chunks" value={stats.total_chunks != null ? stats.total_chunks.toLocaleString() : 'unknown'} />
            <StatRow label="Total size" value={stats.total_size_bytes != null ? formatBytes(stats.total_size_bytes) : 'unknown'} />
            <p className="col-span-2 text-[11px] text-[var(--color-text-faint)]">{OBJECT_STORE_LIMIT}</p>
            {stats.error && (
              <div className="col-span-2 text-[10px] text-[var(--color-status-pending)]">{stats.error}</div>
            )}
          </div>
        )}
      </div>

      {/* Manifest chain browser */}
      <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2.5 space-y-2">
        <div className="text-[10px] font-medium uppercase tracking-wider text-[var(--color-text-faint)]">Manifest Chain (last 20)</div>

        {chainRefused && <p className="text-[11px] text-[var(--color-status-pending)]">{chainRefused}</p>}

        {chain === null ? (
          chainRefused ? null : <p className="text-[11px] text-[var(--color-text-faint)]">{error != null ? 'Not loaded.' : 'Loading…'}</p>
        ) : chain.entries.length === 0 ? (
          <>
            <p className="text-[11px] text-[var(--color-text-faint)] italic">{emptyChainText(chain)}</p>
            {chain.command && <CliRefRow cmd={chain.command} label="Run where the store is configured" />}
          </>
        ) : (
          <div style={{ maxHeight: 200, overflow: 'auto' }}>
            {chainWarnings(chain).map((warning) => (
              <p key={warning} className="text-[10px] text-[var(--color-status-pending)]">{warning}</p>
            ))}
            <table className="w-full text-[10px]">
              <thead>
                <tr className="text-left text-[var(--color-text-faint)] border-b border-[var(--color-border)]">
                  <th className="pb-1 pr-3 font-medium">Hash</th>
                  <th className="pb-1 pr-3 font-medium">Tenant</th>
                  <th className="pb-1 pr-3 font-medium">Run ID</th>
                  <th className="pb-1 pr-3 font-medium">Operation</th>
                  <th className="pb-1 pr-3 font-medium">Timestamp</th>
                  <th className="pb-1 font-medium">Entry size</th>
                </tr>
              </thead>
              <tbody>
                {chain.entries.map((e, i) => (
                  <tr key={i} className="border-b border-[var(--color-border)] last:border-0">
                    <td className="py-1 pr-3 font-mono text-[var(--color-text-muted)]">{e.hash}</td>
                    <td className="py-1 pr-3 font-mono text-[var(--color-text-muted)] max-w-[120px] truncate">{e.tenant || '—'}</td>
                    <td className="py-1 pr-3 font-mono text-[var(--color-text-muted)] max-w-[120px] truncate">{e.run_id || '—'}</td>
                    <td className="py-1 pr-3 text-[var(--color-text-muted)]">{e.operation || '—'}</td>
                    <td className="py-1 pr-3 text-[var(--color-text-faint)]">{e.timestamp || '—'}</td>
                    <td className="py-1 text-[var(--color-text-faint)]">{formatBytes(e.size_bytes)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <p className="text-[11px] text-[var(--color-text-faint)] italic leading-relaxed border-l-2 border-[var(--color-border)] pl-2">
        The chain is read from the store that NOVA_OCS_BACKEND and the NOVA_S3_* settings name. {CHAIN_WRITER}
      </p>
    </div>
  );
}
