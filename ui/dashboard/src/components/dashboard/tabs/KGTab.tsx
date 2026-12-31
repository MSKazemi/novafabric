/**
 * KG tab — thin shell over the per-panel modules in `./kg/`.
 * The panels were extracted verbatim (behavior frozen); this file only owns
 * the status + run-id fetches, the header, the About card, and the render
 * order. (DB-KG-1 — Capsule Knowledge Graph tab, v0.18.0; ADR-0067)
 */
import { useCallback, useEffect, useState } from 'react';
import SuggestionsNotice, { LoadFailedNotice } from '../../ui/SuggestionsNotice';
import { useRunIdSuggestions } from '../../../lib/useSuggestions';
import { api } from '../../../lib/api';
import { isRefusal } from '../../../lib/freshness';
import { FEATURE_EXTRAS, FEATURE_NEEDS, useExtraState } from '../../../lib/capabilities';
import { FEATURE_CAPABILITY, isUnavailable, unavailableProps, useCapabilityState } from '../../../lib/featureGate';
import FeatureUnavailable from '../../ui/FeatureUnavailable';
import { CapabilityPending } from '../../ui/CapabilityGate';
import {
  AgentQueryPanel,
  EntityQueuePanel,
  KGAliasPanel,
  KGAuditPanel,
  KGIngestAllPanel,
  KGIngestPanel,
  KGInitPanel,
  KGQueryPanel,
  LineageAnalysisPanel,
  StatusPanel,
  TopologyLayerPanel,
  type KGStatus,
} from './kg';

export default function KGTab() {
  const [status, setStatus] = useState<KGStatus | null>(null);
  const [statusErr, setStatusErr] = useState<string | null>(null);
  // #283: the store panels need KuzuDB (`kuzu`, from the scale-kg extra). When
  // the server reports kuzu missing, say so once instead of eight panels that
  // each fail. A missing `cachetools` alone does not gate them. The alias table
  // and the entity review queue are SQLite and stay visible either way.
  const kgExtra = useExtraState(FEATURE_EXTRAS.knowledgeGraph, FEATURE_NEEDS.knowledgeGraph);
  // #283: and when /api/version says this server does not mount the KG routes
  // at all, say that instead (`unknown` — an older server — changes nothing).
  const kgRoute = useCapabilityState(FEATURE_CAPABILITY.knowledgeGraph.capability);
  // Held (no store call) until the first /api/version read answers.
  const routeHeld = isUnavailable(kgRoute) || kgRoute.state === 'pending';
  const runs = useRunIdSuggestions(undefined, routeHeld);
  const runIds = runs.values;

  const loadStatus = useCallback(() => {
    return api.kgStatus()
      .then((s) => { setStatus(s); setStatusErr(null); })
      .catch((e) => {
        if (isRefusal(e)) setStatus(null);
        setStatusErr((e as Error).message);
      });
  }, []);
  useEffect(() => {
    if (!routeHeld) void loadStatus();
  }, [routeHeld, loadStatus]);
  const [statusRetrying, setStatusRetrying] = useState(false);
  const retryStatus = () => {
    setStatusRetrying(true);
    void loadStatus().finally(() => setStatusRetrying(false));
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-[var(--color-text)]">Capsule Knowledge Graph</h2>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            Auto-discovered topology: agents, models, MCP servers, tools, endpoints — CRDT-aggregated across capsules (ADR-0067)
          </p>
        </div>
        <div className="flex gap-1.5">
          {(['ADR-0067', 'v0.27.0'] as const).map((label) => (
            <span
              key={label}
              className="whitespace-nowrap text-2xs font-mono uppercase tracking-wider px-1.5 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text-faint)]"
            >
              {label}
            </span>
          ))}
        </div>
      </div>

      {isUnavailable(kgRoute) ? (
        <FeatureUnavailable {...unavailableProps(FEATURE_CAPABILITY.knowledgeGraph, kgRoute)} />
      ) : kgRoute.state === 'pending' ? (
        <CapabilityPending />
      ) : kgExtra.state === 'unavailable' ? (
        <FeatureUnavailable
          feature="Capsule Knowledge Graph store"
          reason={`the KG store needs KuzuDB from the scale-kg extra, and this server is missing: ${kgExtra.missing.join(', ')}. Alias management and the entity review queue below do not need it.`}
          enable={kgExtra.install}
          cli="nova kg status"
        />
      ) : (
        <>
          <StatusPanel status={status} error={statusErr} />
          <LoadFailedNotice
            what="the KG store status"
            effect={status ? 'The figures above are from the last successful read and may not be current.' : 'The store status is unknown.'}
            error={statusErr}
            retrying={statusRetrying}
            onRetry={retryStatus}
          />
          <SuggestionsNotice what="run suggestions" suggestions={runs} />
          <TopologyLayerPanel />
          <AgentQueryPanel runIds={runIds} />
          <KGInitPanel onDone={loadStatus} />
          <KGIngestPanel capsuleDirs={runIds} />
          <KGIngestAllPanel onDone={loadStatus} />
          <KGQueryPanel />
          <KGAuditPanel />
        </>
      )}
      {/* Reads a capsule's lineage, not the KG store: shown without KuzuDB too. */}
      <LineageAnalysisPanel runIds={runIds} />
      <EntityQueuePanel />
      <KGAliasPanel />

      <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-2">
        <p className="text-[10px] font-semibold uppercase tracking-wider text-[var(--color-text-faint)]">
          About the Capsule KG
        </p>
        <p className="text-xs text-[var(--color-text-muted)]">
          The KG is a <span className="font-semibold">secondary derived artifact</span> built from
          observed capsule events. It is stored in a SEPARATE KuzuDB instance from lineage and
          accumulates CRDT counts so distributed collectors can merge without coordination.
        </p>
        <ul className="text-xs text-[var(--color-text-muted)] space-y-1 pl-3 list-disc">
          <li>Optional extra: <code className="font-mono">pip install 'novafabric[scale-kg]'</code> (kuzu&gt;=0.11.3)</li>
        </ul>
      </div>
    </div>
  );
}
