/**
 * Route-capability feature states (#283, second slice).
 *
 * Which views a server can answer is read from ONE place: the capability list
 * in `GET /api/version` (lib/versionContract.ts), which the server derives from
 * the routes it actually mounted. A view whose capability is absent shows the
 * shared "not available here" state (components/ui/FeatureUnavailable.tsx)
 * with the reason, how to enable it and — where one exists — the equivalent
 * `nova` command, instead of calling a route that is not there.
 *
 * Four states:
 *
 *   - `available`   — the server lists the capability;
 *   - `not-enabled` — absent, and the server says it depends on a
 *                     `nova serve` flag (configuration, not a version gap);
 *   - `not-served`  — absent and not flag-dependent: this server release does
 *                     not mount the route;
 *   - `unknown`     — nothing readable yet, or a server that predates
 *                     `/api/version` (404), or the read failed. The view
 *                     behaves exactly as it did before this module existed:
 *                     it calls its route and the server answers. No older
 *                     server loses a view it could serve.
 *
 * Optional-extra gating (sigstore, the KG store's KuzuDB) stays in
 * lib/capabilities.ts: an installed Python extra is not a mounted route, and
 * `/api/doctor` remains its source.
 */
import { FLAG_HINTS, capabilityLabel, useContractDiagnosis, type ContractDiagnosis } from './versionContract';

export type CapabilityState =
  | { state: 'available' }
  | { state: 'not-enabled'; flag: string | null }
  | { state: 'not-served'; serverVersion: string | null; dashboardVersion: string }
  | { state: 'unknown' };

/** The `nova serve` flag that mounts each flag-dependent capability (see FLAG_HINTS). */
export const ENABLE_FLAG: Readonly<Record<string, string>> = {
  topology: '--topology',
  topology_live: '--tv5',
};

/** Pure: the state of `capability` for one diagnosis (`null` = still loading). */
export function capabilityState(d: ContractDiagnosis | null, capability: string): CapabilityState {
  // `unknown` covers a failed or malformed read; `unreported` is a server
  // without /api/version. Neither is evidence a route is missing.
  if (!d || d.status === 'unknown' || d.status === 'unreported') return { state: 'unknown' };
  if (d.served.includes(capability)) return { state: 'available' };
  if (d.notEnabled.includes(capability)) {
    return { state: 'not-enabled', flag: ENABLE_FLAG[capability] ?? null };
  }
  return { state: 'not-served', serverVersion: d.serverVersion, dashboardVersion: d.dashboardVersion };
}

/** React hook: the state of one capability, from the shared `/api/version` read. */
export function useCapabilityState(capability: string): CapabilityState {
  return capabilityState(useContractDiagnosis(), capability);
}

/** Whether the view must be replaced by the "not available here" state. */
export function isUnavailable(s: CapabilityState): s is Extract<CapabilityState, { state: 'not-enabled' | 'not-served' }> {
  return s.state === 'not-enabled' || s.state === 'not-served';
}

/** A view gated on one capability, with the CLI command that does the same job. */
export interface GatedFeature {
  capability: string;
  /** Human name shown in the state. Defaults to the capability's label. */
  feature?: string;
  /**
   * The equivalent `nova` command, only where one really exists. Every entry
   * is checked against the generated CLI registry (which a pytest guard keeps
   * in sync with the real Typer tree): command path and every `--flag`.
   * UPPERCASE words are placeholders for a value the reader supplies.
   */
  cli?: string;
}

/**
 * Tabs whose primary view reads one capability's route. A tab not listed here
 * is never gated (runs, home and the rest keep their own error handling).
 * The KG tab is gated inside KGTab: only its store panels need the route.
 */
export const TAB_CAPABILITY: Readonly<Record<string, GatedFeature>> = {
  analytics: { capability: 'analytics' },
  dashboards: { capability: 'dashboards', cli: 'nova dashboard list' },
  registry: { capability: 'registry', cli: 'nova list' },
  lineage: { capability: 'lineage', cli: 'nova lineage export-graph' },
  evidence: { capability: 'evidence' },
  holds: { capability: 'holds', cli: 'nova hold list REGISTRY' },
  reports: { capability: 'reports' },
  incidents: { capability: 'incidents', cli: 'nova incident list' },
  alerts: { capability: 'alerts' },
};

/** Gated surfaces that are not whole tabs. */
export const FEATURE_CAPABILITY = {
  knowledgeGraph: { capability: 'knowledge_graph', feature: 'Capsule Knowledge Graph store', cli: 'nova kg status' },
  liveTopology: { capability: 'topology', feature: 'Live topology' },
} as const satisfies Readonly<Record<string, GatedFeature>>;

/** The props FeatureUnavailable needs for an unavailable capability. */
export function unavailableProps(
  f: GatedFeature,
  s: Extract<CapabilityState, { state: 'not-enabled' | 'not-served' }>,
): { feature: string; reason: string; enable: string; enableNote: string; cli?: string } {
  const feature = f.feature ?? capabilityLabel(f.capability);
  if (s.state === 'not-enabled') {
    return {
      feature,
      reason: s.flag
        ? `this server was started without ${s.flag}, so the routes behind this view are not mounted.`
        : `this server was not started with the nova serve option that mounts this view (${FLAG_HINTS[f.capability] ?? 'see nova serve --help'}).`,
      // `nova serve` refuses to start without --experimental (ADR-0027 gate).
      enable: s.flag ? `nova serve --experimental ${s.flag}` : 'nova serve --help',
      enableNote: 'stop nova serve and start it again with this flag, keeping your other options',
      cli: f.cli,
    };
  }
  const server = s.serverVersion ? `novafabric ${s.serverVersion}` : 'the server';
  const target = s.dashboardVersion !== 'unknown' ? `'novafabric>=${s.dashboardVersion}'` : 'novafabric';
  return {
    feature,
    reason: `${server} does not serve this view: its /api/version capability list leaves out "${f.capability}", so the route is not mounted on this release.`,
    enable: `pip install --upgrade ${target}`,
    enableNote: 'on the server host, then restart nova serve',
    cli: f.cli,
  };
}
