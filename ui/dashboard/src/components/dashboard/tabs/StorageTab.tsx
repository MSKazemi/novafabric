/**
 * Storage & Recovery — WORM storage, collector health, and DB recovery:
 *   nova storage inspect/validate   → object-store + S3 Object Lock checks
 *   nova db upgrade                  → alembic migration
 *   nova rebuild-metadata-db         → disaster-recovery rebuild (gated)
 *   nova export-system-card          → sealed system/audit card
 */
import { useEffect, useState } from 'react';
import { api } from '../../../lib/api';
import { useMutation } from '../../../lib/useMutation';
import { useUrlState } from '../../../lib/useUrlState';
import TabShell from './TabShell';
import ActionButton from '../../ui/ActionButton';
import ActionGateNote, { ActionGateNotes, useActionAvailability } from '../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../lib/featureGate';
import LoadError from '../../ui/LoadError';
import CopyButton from '../../ui/CopyButton';
import DataTable, { type Column } from '../../ui/DataTable';
import { downloadBlob } from '../dashboards/model';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import { collectorFreshnessText } from '../../../lib/collectorFreshness';
import { COLLECTOR_LIMIT, OBJECT_STORE_LIMIT } from '../../../lib/metricLimits';

interface ChainEntry { hash: string; run_id: string; timestamp: string; size_bytes: number }

function Stat({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2">
      <div className="text-[9px] uppercase tracking-wider text-[var(--color-text-faint)]">{label}</div>
      <div className="text-sm font-mono text-[var(--color-text)] mt-0.5">{value}</div>
    </div>
  );
}

/** What the signing route does, said before it runs: it can create a key, and keeps no card. */
function SystemCardEffects({ runId }: { runId: string }) {
  return (
    <>
      <p>The server builds a system card for run <code className="font-mono">{runId}</code> and signs it.</p>
      <ul className="list-disc pl-4">
        <li>It signs with <code className="font-mono">$NOVAFABRIC_HOME/keys/ed25519.pem</code>, not the Evidence Bundle signing key.</li>
        <li>If that key does not exist, one is created now and kept, also when the card then cannot be built.</li>
        <li>The server writes no card file. This page offers the signed card and the public key for download until you leave it.</li>
        <li>The attempt is recorded in the dashboard audit log, also when it is refused or fails.</li>
      </ul>
      <p>Or write it from the command line: <code className="font-mono break-all">nova export-system-card CAPSULE_DIR --output system-card.intoto.json</code></p>
    </>
  );
}

/** The server keeps no card file, so the signed card and its public key are saved from here. */
function SignedCardFiles({ runId, sealed, publicKey }: { runId: string; sealed: unknown; publicKey: string }) {
  const card = `system-card-${runId}.intoto.json`;
  const key = `system-card-${runId}.pub.pem`;
  const verify = `nova verify-envelope ${card} --key ${key}`;
  const save = (name: string, text: string) => downloadBlob(new Blob([text]), name);
  return (
    <div className="space-y-1 text-xs text-[var(--color-text-muted)]">
      <div className="flex flex-wrap items-center gap-2">
        <ActionButton size="sm" onClick={() => save(card, JSON.stringify(sealed, null, 2))}>Download signed card</ActionButton>
        <ActionButton size="sm" onClick={() => save(key, publicKey)}>Download public key</ActionButton>
      </div>
      <p>Verify with: <code className="font-mono break-all">{verify}</code> <CopyButton text={verify} /></p>
      <p>A pass shows the card is unchanged since this key signed it, not who holds the key.</p>
    </div>
  );
}

export default function StorageTab() {
  const [stats, setStats] = useState<Awaited<ReturnType<typeof api.storageStats>> | null>(null);
  const [collector, setCollector] = useState<Awaited<ReturnType<typeof api.collectorStatus>> | null>(null);
  const [chain, setChain] = useState<ChainEntry[]>([]);
  const [chainLoading, setChainLoading] = useState(true);
  const [chainError, setChainError] = useState<string | null>(null);
  const [runId, setRunId] = useUrlState('run_id', '');
  const [statsError, setStatsError] = useState<unknown>(null);
  const [collectorError, setCollectorError] = useState<unknown>(null);

  const load = () => {
    setStatsError(null);
    setCollectorError(null);
    api.storageStats().then(setStats).catch((e) => { setStats(null); setStatsError(e); });
    api.collectorStatus().then(setCollector).catch((e) => { setCollector(null); setCollectorError(e); });
    setChainLoading(true);
    setChainError(null);
    api.storageManifestChain(50)
      .then((r) => setChain(r.entries ?? []))
      .catch((e) => setChainError(e instanceof Error ? e.message : String(e)))
      .finally(() => setChainLoading(false));
  };
  useEffect(load, []);

  const validate = useMutation(() => api.storageValidate(), { silentSuccess: true });
  const inspect = useMutation((rid: string) => api.storageInspect(rid), { silentSuccess: true });
  const dbUpgrade = useMutation(() => api.dbUpgrade(), { successMessage: 'DB migrated to head' });
  const systemCard = useMutation((rid: string) => api.exportSystemCard(rid), { successMessage: 'System card sealed' });
  const rebuild = useMutation(() => api.rebuildMetadataDb(), {
    successMessage: (r) => `Rebuilt — ${r.capsules_found ?? 0} capsules`,
  });
  const upgradeGate = useActionAvailability(FEATURE_CAPABILITY.dbUpgrade);
  const rebuildGate = useActionAvailability(FEATURE_CAPABILITY.dbRebuild);
  const cardGate = useActionAvailability(FEATURE_CAPABILITY.systemCard);

  const chainCols: Column<ChainEntry>[] = [
    { key: 'hash', header: 'Hash', className: 'w-44', render: (r) => <span className="font-mono text-[10px] truncate">{r.hash}</span> },
    { key: 'run_id', header: 'Run', className: 'flex-1', render: (r) => <span className="font-mono text-[10px] truncate">{r.run_id}</span> },
    { key: 'timestamp', header: 'Timestamp', className: 'w-44', sortValue: (r) => r.timestamp, render: (r) => <span className="text-[10px]">{r.timestamp}</span> },
    { key: 'size_bytes', header: 'Size', className: 'w-24', align: 'right', sortValue: (r) => r.size_bytes, render: (r) => `${(r.size_bytes / 1024).toFixed(1)} KB` },
  ];

  const rid = runId.trim();
  const signed = systemCard.result;
  const freshness = collector?.detected
    ? collectorFreshnessText(collector.stale, collector.age_seconds)
    : null;

  return (
    <TabShell
      title="Storage & Recovery"
      subtitle="WORM object store, collector health, and metadata-DB recovery."
      cli={['nova storage inspect', 'nova storage validate', 'nova db upgrade', 'nova rebuild-metadata-db', 'nova export-system-card']}
      help="WORM stats and the manifest chain are read-only. Destructive recovery (rebuild-metadata-db, db upgrade) is confirmation-gated per the safe-mutations policy."
      actions={<ActionButton onClick={load} variant="ghost" size="sm">Refresh</ActionButton>}
    >
      {/* Storage stats */}
      <section className="space-y-2">
        <h3 className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">Object store (WORM)</h3>
        {statsError ? (
          <LoadError what="object store statistics" error={statsError} cli="nova storage inspect" />
        ) : !stats ? (
          <p className="text-xs text-[var(--color-text-faint)]">Loading…</p>
        ) : stats.configured !== false ? (
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
            <Stat label="Backend" value={stats.backend_type || '—'} />
            <Stat label="Chunks" value={stats.total_chunks ?? '—'} />
            <p className="col-span-full text-[11px] text-[var(--color-text-faint)]">{OBJECT_STORE_LIMIT}</p>
          </div>
        ) : (
          <p className="text-xs text-[var(--color-text-faint)]">Object store not configured.</p>
        )}
        <div className="flex flex-wrap items-end gap-2 pt-1">
          <ActionButton onClick={() => validate.run()} pending={validate.pending}>Validate WORM setup</ActionButton>
          {validate.result && (
            <span className={validate.result.ok ? 'text-xs text-[var(--color-status-success)]' : 'text-xs text-[var(--color-status-failure)]'}>
              {validate.result.ok ? '✓ valid' : validate.result.error ?? 'invalid'}
            </span>
          )}
        </div>
      </section>

      {/* Collector */}
      <section className="space-y-2">
        <h3 className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">Collector</h3>
        {collectorError ? (
          <LoadError what="collector status" error={collectorError} />
        ) : !collector ? (
          <p className="text-xs text-[var(--color-text-faint)]">Loading…</p>
        ) : collector.detected ? (
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
            {freshness && (
              <p className="col-span-full text-xs text-[var(--color-status-pending)]">{freshness}</p>
            )}
            <Stat label="Spool lag" value={collector.spool_lag ?? '—'} />
            <Stat label="Sign p99" value={collector.signing_p99_ms != null ? `${collector.signing_p99_ms} ms` : '—'} />
            <Stat label="Events/s" value={collector.events_per_sec ?? '—'} />
            <Stat label="Version" value={collector.collector_version ?? '—'} />
            <p className="col-span-full text-[11px] text-[var(--color-text-faint)]">{COLLECTOR_LIMIT}</p>
          </div>
        ) : (
          <p className="text-xs text-[var(--color-text-faint)]">
            No collector detected (local mode). Nothing in NovaFabric writes the health file;
            a status appears only when an external writer keeps it up to date.
          </p>
        )}
      </section>

      {/* Manifest chain */}
      <section className="space-y-2">
        <h3 className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">Manifest chain</h3>
        <DataTable
          columns={chainCols}
          rows={chain}
          rowKey={(r) => r.hash}
          loading={chainLoading}
          error={chainError}
          onRetry={load}
          maxHeight={260}
          minWidth={720}
        />
      </section>

      {/* Per-run inspect + system card */}
      <section className="rounded border border-[var(--color-border)] p-4 space-y-2">
        <h3 className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">Per-run</h3>
        <div className="flex flex-wrap items-end gap-2">
          <label className="flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]">
            Run ID
            <input
              value={runId}
              onChange={(e) => setRunId(e.target.value)}
              placeholder="01JABC…"
              className={`${FIELD_EDGE} w-64 px-2 py-1 text-xs font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]`}
            />
          </label>
          <ActionButton onClick={() => inspect.run(rid)} pending={inspect.pending} disabled={!rid}>Inspect storage</ActionButton>
          <ActionButton
            onClick={() => systemCard.run(rid)}
            pending={systemCard.pending}
            disabled={!rid || !cardGate.enabled}
            variant="primary"
            confirm={{ title: 'Sign a system card?', body: <SystemCardEffects runId={rid} />, confirmLabel: 'Sign card' }}
          >
            Export system card
          </ActionButton>
        </div>
        <ActionGateNote availability={cardGate} />
        {signed?.ok && signed.public_key_pem && (
          <SignedCardFiles runId={signed.run_id} sealed={signed.sealed} publicKey={signed.public_key_pem} />
        )}
        {inspect.result && (
          <pre className="whitespace-pre-wrap font-mono text-[10px] text-[var(--color-text-muted)] bg-[var(--color-bg-sunken)] rounded p-2 max-h-48 overflow-auto">{JSON.stringify(inspect.result, null, 2)}</pre>
        )}
      </section>

      {/* Recovery — gated */}
      <section className="rounded border border-[color-mix(in_oklab,var(--color-status-failure)_25%,transparent)] p-4 space-y-2">
        <h3 className="text-xs font-semibold text-[var(--color-status-failure)] uppercase tracking-wider">Recovery (destructive)</h3>
        <p className="text-[10px] text-[var(--color-text-faint)]">Global-scope operations. Confirmation required.</p>
        <div className="flex flex-wrap items-center gap-2">
          <ActionButton
            onClick={() => dbUpgrade.run()}
            pending={dbUpgrade.pending}
            disabled={!upgradeGate.enabled}
            variant="danger"
            confirm={{ title: 'Run DB migration?', body: 'Applies alembic migrations to the active metadata backend.', confirmLabel: 'Upgrade', tone: 'danger' }}
          >
            DB upgrade → head
          </ActionButton>
          <ActionButton
            onClick={() => rebuild.run()}
            pending={rebuild.pending}
            disabled={!rebuildGate.enabled}
            variant="danger"
            confirm={{ title: 'Rebuild metadata DB?', body: 'Replays the manifest chain log to reconstruct the metadata DB. Global scope; can take minutes.', confirmLabel: 'Rebuild', tone: 'danger' }}
          >
            Rebuild metadata DB
          </ActionButton>
          {rebuild.result?.ok && (
            <span className="text-xs text-[var(--color-status-success)] font-mono">
              {rebuild.result.capsules_found} capsules in {rebuild.result.time_to_replay_seconds?.toFixed(1)}s
            </span>
          )}
        </div>
        <ActionGateNotes gates={[upgradeGate, rebuildGate]} />
      </section>
    </TabShell>
  );
}
