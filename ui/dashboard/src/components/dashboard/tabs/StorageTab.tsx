/**
 * Storage & Recovery — WORM storage, collector health, and DB recovery:
 *   nova storage inspect/validate   → object-store + S3 Object Lock checks
 *   nova db upgrade                  → command only (no API)
 *   nova rebuild-metadata-db         → disaster-recovery rebuild (gated)
 *   nova export-system-card          → sealed system/audit card
 */
import { useEffect, useRef, useState } from 'react';
import { api, type RebuildSource } from '../../../lib/api';
import { useMutation } from '../../../lib/useMutation';
import { useUrlState } from '../../../lib/useUrlState';
import TabShell from './TabShell';
import RetentionSection from './storage/RetentionSection';
import ActionButton from '../../ui/ActionButton';
import ActionGateNote, { useActionAvailability } from '../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../lib/featureGate';
import Icon from '../../ui/primitives/Icon';
import LoadError from '../../ui/LoadError';
import CopyButton from '../../ui/CopyButton';
import DataTable, { type Column } from '../../ui/DataTable';
import { downloadBlob } from '../dashboards/model';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import { DB_UPGRADE_REASON } from '../../../lib/commandOnly';
import { CliRefRow } from './admin/helpers';
import { collectorFreshnessText } from '../../../lib/collectorFreshness';
import { COLLECTOR_LIMIT, OBJECT_STORE_LIMIT, wormCheckLimit } from '../../../lib/metricLimits';
import { CHAIN_WRITER, chainWarnings, emptyChainText, type ChainEntry, type ManifestChain } from '../../../lib/manifestChain';
import { novaCommand, orPlaceholder } from '../../../lib/shell';
import { useCapsuleWord } from '../../../lib/useCapsulePath';
import { Loading } from '../helpers';
import EmptyState from '../../ui/EmptyState';
import { DataStateBadge } from '../triage/StateBadge';
import { useOutage } from '../../../lib/useOutage';
import { useSpokenEnd } from '@/components/ui/useStartAnnouncement';

function Stat({ label, value, mark }: { label: string; value: React.ReactNode; mark?: React.ReactNode }) {
  return (
    <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2">
      <div className="text-[9px] uppercase tracking-wider text-[var(--color-text-faint)]">{label}</div>
      <div className="text-sm font-mono text-[var(--color-text)] mt-0.5">{value}</div>
      {mark}
    </div>
  );
}

/** What the signing route does, said before it runs: it can create a key, and keeps no card. */
function SystemCardEffects({ runId }: { runId: string }) {
  const capsule = useCapsuleWord(runId, [runId]);
  return (
    <>
      <p>The server builds a system card for run <code className="font-mono">{runId}</code> and signs it.</p>
      <ul className="list-disc pl-4">
        <li>It signs with <code className="font-mono">$NOVAFABRIC_HOME/keys/ed25519.pem</code>, not the Evidence Bundle signing key.</li>
        <li>If that key does not exist, one is created now and kept, also when the card then cannot be built.</li>
        <li>The server writes no card file. This page offers the signed card and the public key for download until you leave it.</li>
        <li>The attempt is recorded in the dashboard audit log, also when it is refused or fails.</li>
      </ul>
      <p>Or write it from the command line: <code className="font-mono break-all">{novaCommand('nova export-system-card', { args: [capsule], options: [['--output', 'system-card.intoto.json']] })}</code></p>
    </>
  );
}

/** The server keeps no card file, so the signed card and its public key are saved from here. */
function SignedCardFiles({ runId, sealed, publicKey }: { runId: string; sealed: unknown; publicKey: string }) {
  const card = `system-card-${runId}.intoto.json`;
  const key = `system-card-${runId}.pub.pem`;
  const verify = novaCommand('nova verify-envelope', { args: [card], options: [['--key', key]] });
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

/** The kinds whose bucket the command can find in the environment; `gcs` and `azure_blob` have no setting for it. */
const COMMAND_KINDS = ['s3', 'minio', 'ceph_rgw'];

/** The command that does the rebuild; without a kind the reader fills one in. */
const rebuildCommand = (kind: string | undefined) =>
  novaCommand('nova rebuild-metadata-db', { options: [['--backend', orPlaceholder(kind, 'kind')]] });

/** Why there is no rebuild button here, in one sentence. */
function noRebuildReason(source: RebuildSource | undefined): string {
  const needs = 'The metadata rebuild needs the store that holds the chain log';
  if (!source) return `${needs}, and this server did not say whether it can open one.`;
  if (source.backend === 'local') return `${needs}; this server uses the in-memory local backend.`;
  if (!source.backend) return `${needs}; NOVA_OCS_BACKEND on this server names no backend that NovaFabric knows.`;
  return `${needs}; this server names the ${source.backend} backend, but not the settings to open it.`;
}

/** The rebuild where this server cannot do it: the reason, and the command to run where it can. */
function RebuildByCommand({ source }: { source: RebuildSource | undefined }) {
  const kind = COMMAND_KINDS.find((k) => k === source?.backend);
  return (
    <div role="note" aria-label="Metadata rebuild: not available here" className="space-y-1">
      <p className="flex items-start gap-1.5 text-xs text-[var(--color-text-muted)]">
        <Icon name="storage" size={14} className="mt-0.5 shrink-0" />
        <span>{noRebuildReason(source)}</span>
      </p>
      <CliRefRow cmd={rebuildCommand(kind)} label="Run where the store is configured" />
      {!kind && (
        <p className="text-[10px] text-[var(--color-text-faint)]">
          Replace <code className="font-mono">&lt;kind&gt;</code> with <code className="font-mono">s3</code>,{' '}
          <code className="font-mono">minio</code> or <code className="font-mono">ceph_rgw</code>.
        </p>
      )}
    </div>
  );
}

/** The store that the server's settings name: the one the chain and the rebuild read. */
function namedStoreText({ configured, backend }: RebuildSource): string {
  if (configured) {
    return `The server's settings name an ${backend} store. The manifest chain and the metadata rebuild read it; its chunks and size are not counted here.`;
  }
  const none = 'No object store for the manifest chain or the rebuild';
  if (backend === 'local') return `${none}: NOVA_OCS_BACKEND is unset or local.`;
  if (!backend) return `${none}: NOVA_OCS_BACKEND names no backend that NovaFabric knows.`;
  return `${none}: NOVA_OCS_BACKEND names ${backend}, but not the settings to open it.`;
}

export default function StorageTab({ serverReachable = true }: { serverReachable?: boolean } = {}) {
  const [stats, setStats] = useState<Awaited<ReturnType<typeof api.storageStats>> | null>(null);
  const [collector, setCollector] = useState<Awaited<ReturnType<typeof api.collectorStatus>> | null>(null);
  const [chain, setChain] = useState<ManifestChain | null>(null);
  const [chainLoading, setChainLoading] = useState(true);
  const [chainError, setChainError] = useState<string | null>(null);
  const [runId, setRunId] = useUrlState('run_id', '');
  const [statsError, setStatsError] = useState<unknown>(null);
  const [collectorError, setCollectorError] = useState<unknown>(null);

  // A new load starts a new round: an older round's late answer is dropped.
  const round = useRef(0);
  const load = () => {
    const mine = ++round.current;
    const current = () => mine === round.current;
    setStatsError(null);
    setCollectorError(null);
    setChainLoading(true);
    setChainError(null);
    void Promise.all([
      api.storageStats()
        .then((s) => { if (current()) setStats(s); })
        .catch((e) => { if (current()) { setStats(null); setStatsError(e); } }),
      api.collectorStatus()
        .then((c) => { if (current()) setCollector(c); })
        .catch((e) => { if (current()) { setCollector(null); setCollectorError(e); } }),
      api.storageManifestChain(50)
        .then((c) => { if (current()) setChain(c); })
        .catch((e) => {
          if (current()) { setChain(null); setChainError(e instanceof Error ? e.message : String(e)); }
        })
        .finally(() => { if (current()) setChainLoading(false); }),
    ]).then(() => { if (current()) outage.answered(); });
  };
  useEffect(load, []);
  // What was read before an outage is not current; it is read again when the server is back.
  const outage = useOutage(serverReachable, load);

  const validate = useMutation(() => api.storageValidate(), { silentSuccess: true });
  const inspect = useMutation((rid: string) => api.storageInspect(rid), { silentSuccess: true });
  const systemCard = useMutation((rid: string) => api.exportSystemCard(rid), { successMessage: 'System card sealed' });
  const rebuild = useMutation(() => api.rebuildMetadataDb(), {
    successMessage: (r) => `Rebuilt — ${r.capsules_found ?? 0} capsules`,
  });
  useSpokenEnd(validate.pending, validate.result?.ok && !validate.error ? 'WORM setup check: valid.' : null);
  useSpokenEnd(inspect.pending, inspect.result && !inspect.error ? 'Storage inspection: finished.' : null);
  // A check that passed before an outage says nothing about the setup now.
  const resetValidation = validate.reset;
  useEffect(() => { if (!serverReachable) resetValidation(); }, [serverReachable, resetValidation]);
  const rebuildGate = useActionAvailability(FEATURE_CAPABILITY.dbRebuild);
  const cardGate = useActionAvailability(FEATURE_CAPABILITY.systemCard);

  const chainCols: Column<ChainEntry>[] = [
    { key: 'hash', header: 'Hash', className: 'w-28', render: (r) => <span className="font-mono text-[10px] truncate">{r.hash}</span> },
    { key: 'tenant', header: 'Tenant', className: 'w-28', sortValue: (r) => r.tenant ?? '', render: (r) => <span className="font-mono text-[10px] truncate">{r.tenant}</span> },
    { key: 'run_id', header: 'Run', className: 'flex-1', render: (r) => <span className="font-mono text-[10px] truncate">{r.run_id}</span> },
    { key: 'operation', header: 'Operation', className: 'w-24', render: (r) => <span className="text-[10px]">{r.operation}</span> },
    { key: 'timestamp', header: 'Timestamp', className: 'w-44', sortValue: (r) => r.timestamp, render: (r) => <span className="text-[10px]">{r.timestamp}</span> },
    { key: 'size_bytes', header: 'Entry size', className: 'w-24', align: 'right', sortValue: (r) => r.size_bytes, render: (r) => `${(r.size_bytes / 1024).toFixed(1)} KB` },
  ];

  // Offered only on a clear yes. The route makes its own check either way.
  const rebuildSource = stats?.rebuild_source;
  const canRebuild = rebuildSource?.configured === true;
  const statsPending = !stats && !statsError;

  const rid = runId.trim();
  const signed = systemCard.result;
  const freshness = collector?.detected
    ? collectorFreshnessText(collector.stale, collector.age_seconds)
    : null;
  // Said on each figure too: a backlog read from an old report must not pass for the current one.
  const figureMark = outage.outdated || collector?.stale === true
    ? <DataStateBadge state="stale" />
    : freshness && <span className="text-[10px] text-[var(--color-status-pending)]">age unknown</span>;

  return (
    <TabShell
      title="Storage & Recovery"
      subtitle="WORM object store, collector health, and metadata-DB recovery."
      cli={['nova storage inspect', 'nova storage validate', 'nova db upgrade', 'nova rebuild-metadata-db', 'nova export-system-card']}
      help="WORM stats and the manifest chain are read-only. The metadata DB rebuild is confirmation-gated per the safe-mutations policy; schema upgrades run from the command line only."
      actions={<ActionButton onClick={load} variant="ghost" size="sm">Refresh</ActionButton>}
    >
      {outage.outdated && (
        <p
          role="status"
          aria-label={serverReachable ? 'Read before an outage' : 'Server unreachable'}
          className="flex flex-wrap items-center gap-2 text-xs text-[var(--color-status-failure)]"
        >
          <DataStateBadge state="stale" />
          {serverReachable ? 'The server is back and is being read again.' : 'The server is unreachable.'}
          {' '}What is shown below was read before and is not current.
        </p>
      )}

      {/* Storage stats */}
      <section className="space-y-2">
        <h3 className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">Object store (WORM)</h3>
        {statsError ? (
          <LoadError what="object store statistics" error={statsError} cli="nova storage inspect" />
        ) : !stats ? (
          <Loading />
        ) : stats.configured !== false ? (
          <>
            <h4 className="text-[11px] text-[var(--color-text-muted)]">Local folder store</h4>
            <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
              <Stat label="Backend" value={stats.backend_type || '—'} />
              <Stat label="Chunks" value={stats.total_chunks ?? '—'} />
              <p className="col-span-full text-[11px] text-[var(--color-text-faint)]">{OBJECT_STORE_LIMIT}</p>
            </div>
          </>
        ) : (
          <p className="text-xs text-[var(--color-text-faint)]">Local folder store: not configured.</p>
        )}
        {rebuildSource && (
          <p data-testid="object-store-source" className="text-xs text-[var(--color-text-muted)]">{namedStoreText(rebuildSource)}</p>
        )}
        <div className="flex flex-wrap items-end gap-2 pt-1">
          <ActionButton onClick={() => validate.run()} pending={validate.pending}>Validate WORM setup</ActionButton>
          {validate.result && (
            <span className={validate.result.ok ? 'text-xs text-[var(--color-status-success)]' : 'text-xs text-[var(--color-status-failure)]'}>
              {validate.result.ok ? '✓ valid' : validate.result.error ?? 'invalid'}
            </span>
          )}
        </div>
        {validate.result && (
          <p data-testid="worm-check-limit" className="text-[11px] text-[var(--color-text-faint)]">
            {wormCheckLimit(validate.result.bucket ?? 'nova-capsules')}
          </p>
        )}
      </section>

      {/* Collector */}
      <section className="space-y-2">
        <h3 className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">Collector</h3>
        {collectorError ? (
          <LoadError what="collector status" error={collectorError} />
        ) : !collector ? (
          <Loading />
        ) : collector.detected ? (
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
            {freshness && (
              <p className="col-span-full text-xs text-[var(--color-status-pending)]">{freshness}</p>
            )}
            <Stat label="Spool lag" value={collector.spool_lag ?? '—'} mark={collector.spool_lag != null && figureMark} />
            <Stat label="Sign p99" value={collector.signing_p99_ms != null ? `${collector.signing_p99_ms} ms` : '—'} mark={collector.signing_p99_ms != null && figureMark} />
            <Stat label="Events/s" value={collector.events_per_sec ?? '—'} mark={collector.events_per_sec != null && figureMark} />
            <Stat label="Version" value={collector.collector_version ?? '—'} />
            <p className="col-span-full text-[11px] text-[var(--color-text-faint)]">{COLLECTOR_LIMIT}</p>
          </div>
        ) : (
          <EmptyState
            variant="inline"
            message="No collector detected (local mode)."
            hint="Nothing in NovaFabric writes the health file; a status appears only when an external writer keeps it up to date."
          />
        )}
      </section>

      {/* Manifest chain */}
      <section className="space-y-2">
        <h3 className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">Manifest chain</h3>
        <p className="text-[11px] text-[var(--color-text-faint)]">{CHAIN_WRITER}</p>
        {chain?.available === false ? (
          <div className="space-y-1">
            <p className="text-xs text-[var(--color-text-muted)]">{emptyChainText(chain)}</p>
            {chain.command && <CliRefRow cmd={chain.command} label="Run where the store is configured" />}
          </div>
        ) : (
          <>
            <p className="text-[11px] text-[var(--color-text-faint)]">
              The newest record of each chain (one per tenant and run). The links between records are not checked here.
            </p>
            {!!chain?.entries.length && chainWarnings(chain).map((warning) => (
              <p key={warning} className="text-xs text-[var(--color-status-pending)]">{warning}</p>
            ))}
            <DataTable
              columns={chainCols}
              rows={chain?.entries ?? []}
              rowKey={(r) => `${r.tenant}/${r.run_id}`}
              loading={chainLoading}
              error={chainError ?? (chain?.error ? `Manifest chain unknown: ${chain.error}.` : null)}
              empty={chain ? <p className="text-xs text-[var(--color-text-faint)]">{emptyChainText(chain)}</p> : undefined}
              onRetry={load}
              maxHeight={260}
              minWidth={820}
            />
          </>
        )}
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

      <RetentionSection />

      {/* Recovery — gated */}
      <section className="rounded border border-[color-mix(in_oklab,var(--color-status-failure)_25%,transparent)] p-4 space-y-2">
        <h3 className="text-xs font-semibold text-[var(--color-status-failure)] uppercase tracking-wider">Recovery (destructive)</h3>
        <p className="text-[10px] text-[var(--color-text-faint)]">
          Global-scope operations.{canRebuild && ' Confirmation required.'}
        </p>
        {statsPending && (
          <p className="text-xs text-[var(--color-text-faint)]">Checking whether this server can rebuild the metadata DB…</p>
        )}
        {!statsPending && !canRebuild && <RebuildByCommand source={rebuildSource} />}
        {canRebuild && <div className="flex flex-wrap items-center gap-2">
          <ActionButton
            onClick={() => rebuild.run()}
            pending={rebuild.pending}
            disabled={!rebuildGate.enabled}
            variant="danger"
            confirm={{ title: 'Rebuild metadata DB?', body: `Reads the manifest chain log from the server's ${rebuildSource.backend} store and replays it into the file exports/nova-metadata-rebuild.db under the server's NOVAFABRIC_HOME. The live database is not replaced. Global scope; can take minutes.`, confirmLabel: 'Rebuild', tone: 'danger' }}
          >
            Rebuild metadata DB
          </ActionButton>
          {rebuild.result?.ok && (
            <span className="text-xs text-[var(--color-status-success)] font-mono">
              {rebuild.result.capsules_found} capsules in {rebuild.result.time_to_replay_seconds?.toFixed(1)}s
            </span>
          )}
        </div>}
        {rebuild.result?.target_db && (
          <p className="text-[10px] text-[var(--color-text-muted)] [overflow-wrap:anywhere]">
            Rebuild written to <code className="font-mono">{rebuild.result.target_db}</code>. The live database is not replaced.
          </p>
        )}
        {canRebuild && <ActionGateNote availability={rebuildGate} />}
        {canRebuild && !rebuildGate.enabled && (
          <CliRefRow cmd={rebuildCommand(rebuildSource.backend ?? undefined)} label="Run on the server host" />
        )}
        {/* `POST /api/db/upgrade` always answers 501, so the command stands in for a button. */}
        <p className="text-[10px] text-[var(--color-text-faint)]">{DB_UPGRADE_REASON}</p>
        <CliRefRow cmd="nova db upgrade" label="Run on the server host" />
      </section>
    </TabShell>
  );
}
