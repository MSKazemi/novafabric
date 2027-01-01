// P8-P10: Maintenance (safe, idempotent mutations). Extracted verbatim from
// InfraTab.tsx (dashboard-modernization split).
import { api } from '../../../../lib/api';
import { useMutation } from '../../../../lib/useMutation';
import ActionButton from '../../../ui/ActionButton';
import { BADGE_COLOR } from './badges';
import { FEATURE_CAPABILITY, isUnavailable, unavailableProps, useCapabilityState } from '../../../../lib/featureGate';
import FeatureUnavailable from '../../../ui/FeatureUnavailable';
import { ActionGateNotes, useActionAvailability } from '../../../ui/ActionGateNote';
import CliEquivalent, { NoCliCommand } from '../../../ui/CliEquivalent';
import { novaCommand, placeholder } from '../../../../lib/shell';
import { SERVER_GRAPH, SERVER_STORE_NOTE } from '../kg/serverStores';

const KG_REINGEST = novaCommand('nova kg ingest', {
  options: ['--all', ['--capsule-dir', placeholder('capsule_dir')], ['--path', SERVER_GRAPH]],
});

export default function MaintenanceCard() {
  // Each action is idempotent and lossless: reindex rebuilds a cache that is
  // always regenerable from capsules; topology re-seed merges (duplicate node
  // IDs are no-ops); KG rebuild re-ingests. All confirm-gated per the
  // dashboard safe-mutations policy — none deletes user data.
  const reindex = useMutation(() => api.reindexRuns(), {
    successMessage: (r) => `Reindexed ${r.reindexed ?? 0} run(s) — ${r.total ?? 0} total`,
  });
  const reseed = useMutation(() => api.topologySeed(), {
    failureOf: (r) => (r.errors?.length ? `Topology seed had errors: ${r.errors.join('; ')}` : null),
    successMessage: (r) => `Topology seeded — +${r.agents_added ?? 0} agents, +${r.edges_added ?? 0} edges`,
  });
  // #283: /api/topology/seed is mounted only with `nova serve --topology`; when
  // /api/version says it is not, the button is disabled and the reason shown
  // (and it stays disabled while the first read is outstanding).
  const topology = useCapabilityState(FEATURE_CAPABILITY.liveTopology.capability);
  const kgRebuild = useMutation(() => api.kgIngestAll(), {
    successMessage: (r) => (r.total === 0 ? 'No capsule found: nothing was re-ingested' : 'Knowledge graph re-ingested'),
    failureOf: (r) => (r.failed > 0 ? `KG rebuild: ${r.failed} of ${r.total} capsule(s) failed` : null),
  });
  const reindexGate = useActionAvailability(FEATURE_CAPABILITY.runsReindex);
  const kgGate = useActionAvailability(FEATURE_CAPABILITY.kgIngestAll);
  // The topology capability has its own state below; this adds only the scope.
  const reseedGate = useActionAvailability(FEATURE_CAPABILITY.topologySeed);

  return (
    <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div>
        <div className="flex items-center gap-2 flex-wrap">
          <h3 className="text-sm font-semibold text-[var(--color-text)]">Maintenance</h3>
          <span className={`text-2xs uppercase tracking-wider px-1.5 py-0.5 rounded border font-medium ${BADGE_COLOR['partial']}`}>
            safe · idempotent
          </span>
        </div>
        <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5 font-mono">
          Confirmation-gated recompute actions — none deletes data
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <ActionButton
          onClick={() => reindex.run()}
          pending={reindex.pending}
          disabled={!reindexGate.enabled}
          confirm={{ title: 'Reindex runs cache?', body: 'Rebuilds the runs index from every capsule on disk (INSERT-OR-REPLACE). Lossless and idempotent.', confirmLabel: 'Reindex' }}
        >
          Reindex runs cache
        </ActionButton>
        <ActionButton
          onClick={() => reseed.run()}
          pending={reseed.pending}
          disabled={isUnavailable(topology) || topology.state === 'pending' || reseedGate.status === 'not-permitted'}
          confirm={{ title: 'Re-seed topology?', body: 'Merges capsules on disk into the live topology store. Duplicate nodes are no-ops (idempotent). Requires --topology.', confirmLabel: 'Re-seed' }}
        >
          Re-seed topology
        </ActionButton>
        <ActionButton
          onClick={() => kgRebuild.run()}
          pending={kgRebuild.pending}
          disabled={!kgGate.enabled}
          confirm={{ title: 'Rebuild knowledge graph?', body: 'Re-ingests all capsules into the KG (nova kg ingest --all). Idempotent merge.', confirmLabel: 'Rebuild' }}
        >
          Rebuild knowledge graph
        </ActionButton>
      </div>
      {isUnavailable(topology) && (
        <FeatureUnavailable
          {...unavailableProps({ ...FEATURE_CAPABILITY.liveTopology, feature: 'Re-seed topology' }, topology)}
        />
      )}
      <CliEquivalent command="nova ingest-capsule --all" note="run index of the store this shell's NovaFabric settings name" />
      <CliEquivalent command={KG_REINGEST} note={`knowledge graph; ${SERVER_STORE_NOTE}`} />
      <NoCliCommand>re-seeds the topology store of a running console.</NoCliCommand>
      <ActionGateNotes gates={reseedGate.status === 'not-permitted' ? [reindexGate, reseedGate, kgGate] : [reindexGate, kgGate]} />
      {(reindex.result?.error || reseed.result?.errors?.length) && (
        <p className="text-[10px] font-mono text-[var(--color-status-failure)] break-all">
          {reindex.result?.error ?? reseed.result?.errors?.join('; ')}
        </p>
      )}
    </div>
  );
}
