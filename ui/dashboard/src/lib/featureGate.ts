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
 * States:
 *
 *   - `available`   — the server lists the capability;
 *   - `not-enabled` — absent, and the server says it depends on a
 *                     `nova serve` flag (configuration, not a version gap);
 *   - `not-served`  — absent and not flag-dependent: this server release does
 *                     not mount the route;
 *   - `pending`     — the FIRST read has not answered yet. A gated view waits
 *                     (bounded by HOLD_MAX_MS) instead of calling its route and
 *                     then being swapped out;
 *   - `unknown`     — a server that predates `/api/version` (404), a failed or
 *                     unreadable read, the hold expired, or a server whose API
 *                     contract predates the capability's name. The view behaves
 *                     exactly as it did before this module existed: it calls
 *                     its route and the server answers. No older server loses
 *                     a view it could serve.
 *
 * Every consumer shares one store (one read, one bounded retry chain), read
 * through `useSyncExternalStore`. After a readable answer the store re-reads
 * `/api/version` when the page is shown again or the browser comes back online
 * (at most once per REVALIDATE_MIN_MS, never on a timer): a readable re-read
 * replaces the answer, a failed one keeps it and marks it stale
 * (lib/capabilityState.ts `stale`).
 *
 * Optional-extra gating (sigstore, the KG store's KuzuDB) stays in
 * lib/capabilities.ts: an installed Python extra is not a mounted route, and
 * `/api/doctor` remains its source.
 */
import { useSyncExternalStore } from 'react';
import { getConnection } from './api';
import {
  CAPABILITY_SINCE,
  FLAG_HINTS,
  PROBE_RETRY_DELAYS_MS,
  capabilityLabel,
  contractOlder,
  lacksConsoleRead,
  diagnoseContract,
  loadServerVersion,
  peekServerVersion,
  refreshServerVersion,
  resetServerVersionCache,
  type ContractDiagnosis,
  type VersionProbe,
} from './versionContract';

export { CAPABILITY_SINCE };

export type CapabilityState =
  | { state: 'available' }
  | { state: 'not-enabled'; flag: string | null }
  | { state: 'not-served'; serverVersion: string | null; dashboardVersion: string }
  | { state: 'pending' }
  | { state: 'unknown' };

/** The `nova serve` flag that mounts each flag-dependent capability a view needs (see FLAG_HINTS). */
export const ENABLE_FLAG: Readonly<Record<string, string>> = {
  topology: '--topology',
  topology_live: '--tv5',
};

/** Pure: the state of `capability` for one diagnosis (`null` = nothing known). */
export function capabilityState(
  d: ContractDiagnosis | null,
  capability: string,
  since: string | undefined = CAPABILITY_SINCE[capability],
): CapabilityState {
  // `unknown` covers a failed or malformed read; `unreported` is a server
  // without /api/version. Neither is evidence a route is missing.
  if (!d || d.status === 'unknown' || d.status === 'unreported') return { state: 'unknown' };
  if (d.served.includes(capability)) return { state: 'available' };
  // Absent from the list: evidence only if the server's contract knows the name, or if
  // no server that old has the route.
  const none = lacksConsoleRead(capability, d.serverContract);
  if (!none && (!since || contractOlder(d.serverContract, since) !== false)) return { state: 'unknown' };
  if (d.notEnabled.includes(capability)) {
    return { state: 'not-enabled', flag: ENABLE_FLAG[capability] ?? null };
  }
  return { state: 'not-served', serverVersion: d.serverVersion, dashboardVersion: d.dashboardVersion };
}

/** A write the server says the connected credential may not call. */
export interface RouteRefusal {
  required: string;
  held: string;
}

/** Pure: whether the server refuses `route` (`"METHOD /path/{template}"`) to this credential; null = it does not say so. */
export function routeRefusal(d: ContractDiagnosis | null, route: string | undefined): RouteRefusal | null {
  const access = d?.access;
  if (!access || !route || !Object.hasOwn(access.refused, route)) return null;
  const required = access.refused[route];
  return required ? { required, held: access.held_scope } : null;
}

// ---------------------------------------------------------------------------
// One shared store for every consumer.

/** Longest a gated view waits for the first read before rendering as `unknown`. */
export const HOLD_MAX_MS = 3_000;

/** Shortest time between two re-reads of a readable answer (page shown again, back online). */
export const REVALIDATE_MIN_MS = 30_000;

interface Snapshot {
  diagnosis: ContractDiagnosis | null;
  /** True until the first read answers (any answer) or HOLD_MAX_MS passes. */
  firstReadPending: boolean;
  /** True when the latest re-read of a readable answer failed: the answer is kept, unconfirmed. */
  stale: boolean;
}

const INITIAL: Snapshot = { diagnosis: null, firstReadPending: true, stale: false };
let snap: Snapshot = INITIAL;
let storeBase: string | null = null;
let generation = 0;
let nextAttempt = 0;
let lastKind: VersionProbe['kind'] | null = null;
let inFlight = false;
let retryTimer: ReturnType<typeof setTimeout> | undefined;
let holdTimer: ReturnType<typeof setTimeout> | undefined;
let revalidating: Promise<void> | null = null;
let lastRevalidation = 0;
const listeners = new Set<() => void>();

function baseNow(): string {
  try {
    return getConnection().base;
  } catch {
    return ''; // a stubbed api module: one shared entry
  }
}

function publish(next: Snapshot): void {
  snap = next;
  for (const l of [...listeners]) l();
}

function settle(p: VersionProbe): void {
  lastKind = p.kind;
  if (holdTimer) clearTimeout(holdTimer);
  holdTimer = undefined;
  publish({ diagnosis: diagnoseContract(p), firstReadPending: false, stale: false });
}

/**
 * Re-read `/api/version` for a server that gave a readable answer (or a 404).
 * A readable re-read replaces the answer; a failed one keeps it and marks it
 * stale. Without a readable answer there is nothing to confirm: the bounded
 * retry chain owns failed first reads. One re-read at a time.
 */
export function revalidateCapabilities(): Promise<void> {
  if (lastKind !== 'ok' && lastKind !== 'absent') return Promise.resolve();
  if (revalidating) return revalidating;
  const gen = generation;
  lastRevalidation = Date.now();
  const p = refreshServerVersion()
    .then((probe) => {
      if (gen !== generation) return;
      if (probe.kind === 'failed') {
        if (!snap.stale) publish({ ...snap, stale: true });
        return;
      }
      settle(probe);
    })
    .finally(() => {
      if (revalidating === p) revalidating = null;
    });
  revalidating = p;
  return p;
}

function onPageReturn(): void {
  if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
  if (Date.now() - lastRevalidation < REVALIDATE_MIN_MS) return;
  void revalidateCapabilities();
}

function watchPageReturn(on: boolean): void {
  if (typeof window === 'undefined' || typeof document === 'undefined') return;
  if (on) {
    document.addEventListener('visibilitychange', onPageReturn);
    window.addEventListener('online', onPageReturn);
  } else {
    document.removeEventListener('visibilitychange', onPageReturn);
    window.removeEventListener('online', onPageReturn);
  }
}

function attempt(): void {
  const gen = generation;
  const n = nextAttempt++;
  inFlight = true;
  loadServerVersion().then((p) => {
    if (gen !== generation) return;
    inFlight = false;
    // A failed retry never replaces a readable earlier answer.
    if (p.kind === 'failed' && lastKind !== null && lastKind !== 'failed') return;
    settle(p);
    scheduleRetry(n);
  });
}

function scheduleRetry(n: number): void {
  // Bounded, and only while something is listening.
  if (lastKind !== 'failed' || n >= PROBE_RETRY_DELAYS_MS.length || listeners.size === 0) return;
  retryTimer = setTimeout(() => {
    retryTimer = undefined;
    attempt();
  }, PROBE_RETRY_DELAYS_MS[n]);
}

/**
 * Start (or keep) the shared read for the current server. Called on connect so
 * the answer is usually in before any gated view mounts, and by every
 * subscriber. Idempotent per server base.
 */
export function primeCapabilities(): void {
  const base = baseNow();
  if (storeBase === base) return;
  resetCapabilityStore();
  storeBase = base;
  const known = peekServerVersion();
  if (known) {
    settle(known);
    return;
  }
  const gen = generation;
  holdTimer = setTimeout(() => {
    holdTimer = undefined;
    if (gen === generation && snap.firstReadPending) publish({ diagnosis: null, firstReadPending: false, stale: false });
  }, HOLD_MAX_MS);
  attempt();
}

function subscribe(listener: () => void): () => void {
  if (listeners.size === 0) watchPageReturn(true);
  listeners.add(listener);
  primeCapabilities();
  // A chain paused because nothing listened resumes where it stopped (still bounded).
  if (lastKind === 'failed' && !inFlight && !retryTimer && nextAttempt <= PROBE_RETRY_DELAYS_MS.length) {
    scheduleRetry(nextAttempt - 1);
  }
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) watchPageReturn(false);
    if (listeners.size === 0 && retryTimer) {
      clearTimeout(retryTimer);
      retryTimer = undefined;
    }
  };
}

const getSnapshot = (): Snapshot => snap;

/** Test seam: forget everything, cancel timers. */
export function resetCapabilityStore(): void {
  generation++;
  if (retryTimer) clearTimeout(retryTimer);
  if (holdTimer) clearTimeout(holdTimer);
  retryTimer = undefined;
  holdTimer = undefined;
  storeBase = null;
  nextAttempt = 0;
  lastKind = null;
  inFlight = false;
  revalidating = null;
  lastRevalidation = 0;
  snap = INITIAL;
}

/**
 * Forget what the server said when the connection ends: `access` is about the
 * credential, and the next sign-in to the same server may hold another scope.
 * Only the server base keys the caches, and a cookie session can keep its page
 * key across sign-ins, so neither would notice.
 */
export function forgetCapabilities(): void {
  resetServerVersionCache();
  resetCapabilityStore();
}

/**
 * Adopt an answer the version notice already read, without notifying anyone:
 * safe during render, and it lets a view mounted later start from that answer
 * instead of rendering one pending frame.
 */
function adoptSettledAnswer(): void {
  const base = baseNow();
  if (storeBase === base) return;
  const known = peekServerVersion();
  if (!known) return;
  resetCapabilityStore();
  storeBase = base;
  lastKind = known.kind;
  snap = { diagnosis: diagnoseContract(known), firstReadPending: false, stale: false };
}

/** React hook: the state of one capability from the shared store (`pending` during the first read). */
export function useCapabilityState(capability: string): CapabilityState {
  adoptSettledAnswer();
  const s = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  if (s.firstReadPending) return { state: 'pending' };
  return capabilityState(s.diagnosis, capability);
}

/**
 * Whether a background read of `capability` (a badge, a suggestion list, a search source) should
 * go out: resolves once the first read of the capability list has answered, or its bounded wait
 * is over. Only a server that says it lacks the capability is not asked; `unknown` still is.
 */
export function mayRead(capability: string): Promise<boolean> {
  return new Promise((resolve) => {
    let unsubscribe: (() => void) | null = null;
    const answer = (): boolean => {
      if (snap.firstReadPending) return false;
      unsubscribe?.();
      resolve(!isUnavailable(capabilityState(snap.diagnosis, capability)));
      return true;
    };
    unsubscribe = subscribe(answer);
    answer();
  });
}

/** React hook: whether the shared capability answer is stale (a re-read of it failed). */
export function useCapabilityStale(): boolean {
  adoptSettledAnswer();
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot).stale;
}

/** React hook: the server's refusal of one write for this credential, from the shared store. */
export function useRouteRefusal(route: string | undefined): RouteRefusal | null {
  adoptSettledAnswer();
  return routeRefusal(useSyncExternalStore(subscribe, getSnapshot, getSnapshot).diagnosis, route);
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
  /**
   * The write behind the control, as `"METHOD /path/{template}"` of the server's
   * scope table. When the server says this credential may not call it, the
   * control is disabled and says which scope it needs. Set it only where
   * ActionGateNote shows the reason.
   */
  route?: string;
}

/** Gated surfaces that are not whole tabs. A tab's own gate is in lib/tabRegistry.ts. */
export const FEATURE_CAPABILITY = {
  knowledgeGraph: { capability: 'knowledge_graph', feature: 'Capsule Knowledge Graph store', cli: 'nova kg status' },
  liveTopology: { capability: 'topology', feature: 'Live topology' },
  topologySeed: { capability: 'topology', feature: 'Re-seeding the topology', route: 'POST /api/topology/seed' },
  // Linked from the alert triage panel (#276): Inspect, Events and Integrity all read /api/runs/….
  runExplorer: { capability: 'runs', feature: 'Run Explorer' },
  // "Open incident from this alert" in the alert triage panel (#276).
  incidentOpen: { capability: 'incidents', feature: 'Opening an incident', cli: 'nova incident open --title TITLE --classification CLASS --severity LEVEL --occurred-at TIME' },
  // Writes gated on the connected credential's scope as well as on the capability.
  // `cli` is left out where no command makes the same change.
  incidentCreate: {
    capability: 'incidents',
    feature: 'Opening an incident',
    cli: 'nova incident open --title TITLE --classification CLASS --severity LEVEL --occurred-at TIME',
    route: 'POST /api/incidents',
  },
  incidentTransition: {
    capability: 'incidents',
    feature: 'Changing an incident status',
    route: 'POST /api/incidents/{incident_id}/transition',
  },
  holdPlace: { capability: 'holds', feature: 'Placing a legal hold', route: 'POST /api/holds' },
  holdRelease: { capability: 'holds', feature: 'Releasing a legal hold', route: 'POST /api/holds/{hold_id}/release' },
  // `runs` stands for the app factory that registers these next to GET /api/runs.
  runsReindex: { capability: 'runs', feature: 'Reindexing the runs cache', route: 'POST /api/admin/reindex-runs' },
  dbRebuild: {
    capability: 'runs',
    feature: 'Rebuilding the metadata database',
    route: 'POST /api/admin/rebuild-metadata-db',
  },
  systemCard: {
    capability: 'runs',
    feature: 'Signing a system card',
    route: 'POST /api/runs/{run_id}/export-system-card',
  },
  ratchetInit: { capability: 'runs', feature: 'Starting a key ratchet', route: 'POST /api/seal/ratchet/init' },
  ratchetRotate: { capability: 'runs', feature: 'Rotating a key ratchet', route: 'POST /api/seal/ratchet/rotate' },
  sigstoreSign: { capability: 'runs', feature: 'Sigstore signing', route: 'POST /api/seal/sigstore/sign' },
  evalRun: { capability: 'runs', feature: 'Running an eval suite', route: 'POST /api/eval/run' },
  scoreSubmit: { capability: 'runs', feature: 'Submitting a score', route: 'POST /api/runs/{run_id}/scores' },
  classifyManual: {
    capability: 'runs',
    feature: 'Manual classification',
    route: 'POST /api/governance/classify-manual',
  },
  aibomGenerate: { capability: 'runs', feature: 'Generating an AIBOM', route: 'POST /api/aibom/generate' },
  evidenceBind: { capability: 'evidence', feature: 'Binding evidence', route: 'POST /api/evidence/{run_id}/bind' },
  lineageImport: { capability: 'lineage', feature: 'Importing lineage', route: 'POST /api/lineage/import' },
  kgInit: { capability: 'knowledge_graph', feature: 'Initialising the KG schema', route: 'POST /api/kg/init' },
  kgIngest: { capability: 'knowledge_graph', feature: 'Ingesting a capsule into the KG', route: 'POST /api/kg/ingest' },
  kgIngestAll: {
    capability: 'knowledge_graph',
    feature: 'Re-ingesting all capsules into the KG',
    route: 'POST /api/kg/ingest-all',
  },
  // Read a capsule's lineage, not the KG store: served by the app factory, like GET /api/runs.
  // No `route`: they are POSTs of scope `read`, which every credential that sees the tab holds.
  kgDetect: { capability: 'runs', feature: "Scanning a run's lineage for unusual edges" },
  kgAttackPath: { capability: 'runs', feature: "Finding an attack path in a run's lineage" },
  kgBlastRadius: { capability: 'runs', feature: "Tracing an entity through a run's lineage" },
  // SQLite, served without the KG store: gated on scope only, like the panels that hold them.
  kgAlias: { capability: 'runs', feature: 'Registering an alias', route: 'POST /api/kg/aliases' },
  kgReview: { capability: 'runs', feature: 'Reviewing an entity', route: 'POST /api/kg/entity-queue/{item_id}/approve' },
  // Per-action gates (lib/capabilityState.ts). Each names the capability whose
  // representative route is mounted by the same server code as the action's
  // own route (serve/routers/version_contract.py CAPABILITY_ROUTES):
  // "Export evidence" in the Runs tab (POST /api/evidence/{run_id}, served next to GET /api/evidence).
  runEvidenceExport: {
    capability: 'evidence',
    feature: 'Exporting an Evidence Bundle',
    cli: 'nova export-evidence CAPSULE_DIR --output BUNDLE_ZIP --key KEY_PEM',
    route: 'POST /api/evidence/{run_id}',
  },
  // "Export cart" (POST /api/evidence/cart/export is itself the capability's route).
  // No CLI command exports a cart; the alternative is one bundle per capsule.
  evidenceCartExport: {
    capability: 'evidence_cart',
    feature: 'Exporting the evidence cart',
    cli: 'nova export-evidence CAPSULE_DIR --output BUNDLE_ZIP --key KEY_PEM',
    route: 'POST /api/evidence/cart/export',
  },
  dashboardApply: {
    capability: 'dashboards',
    feature: 'Saving a dashboard or widget',
    cli: 'nova dashboard apply SOURCE',
    route: 'POST /api/dashboards/apply',
  },
  // Saving / deleting a server saved view in the Runs tab (POST /api/views, DELETE /api/views/{id}).
  savedViews: { capability: 'saved_views', feature: 'Saving a server view', cli: 'nova view save NAME' },
  // The run actions: POST /api/runs/{run_id}/replay/{forensic,dry-run,semantic,exact},
  // POST /api/runs/{run_id}/redact and DELETE /api/runs/{run_id}. nova serve registers
  // them unconditionally in the same app factory as GET /api/runs, the "runs" route,
  // so a server that serves "runs" serves them and one that does not, does not.
  // Each needs more than `read`, so each names its route: a sign-in the server
  // refuses sees the button disabled with the scope it needs.
  runReplay: { capability: 'runs', feature: 'Forensic replay', cli: 'nova replay CAPSULE_DIR --mode forensic', route: 'POST /api/runs/{run_id}/replay/forensic' },
  runDryRun: { capability: 'runs', feature: 'Replay dry-run', cli: 'nova replay CAPSULE_DIR --mode forensic --dry-run', route: 'POST /api/runs/{run_id}/replay/dry-run' },
  runSemantic: { capability: 'runs', feature: 'Semantic replay analysis', cli: 'nova replay CAPSULE_DIR --mode semantic', route: 'POST /api/runs/{run_id}/replay/semantic' },
  runExact: { capability: 'runs', feature: 'Exact replay eligibility check', cli: 'nova replay CAPSULE_DIR --mode exact', route: 'POST /api/runs/{run_id}/replay/exact' },
  runRedact: { capability: 'runs', feature: 'Re-scanning and redacting a capsule', cli: 'nova redact CAPSULE_DIR', route: 'POST /api/runs/{run_id}/redact' },
  runDelete: {
    capability: 'runs',
    feature: 'Deleting a capsule',
    cli: 'nova capsule delete CAPSULE_ID --registry REGISTRY',
    route: 'DELETE /api/runs/{run_id}',
  },
  // Mutating actions with their own capability name (contract 1.9). A CLI
  // equivalent is named only where one does the same job: serve session tokens
  // and the erasure request queue have none.
  issueToken: { capability: 'admin_tokens', feature: 'Issuing a token' },
  sealBypass: {
    capability: 'seal_bypass',
    feature: 'Creating a SoD bypass',
    cli: 'nova seal bypass CAPSULE_ID --reason REASON --key KEY_PEM --cert CERT_PEM',
    route: 'POST /api/seal/{capsule_id}/bypass',
  },
  erasureRequest: {
    capability: 'erasure',
    feature: 'Requesting erasure',
    route: 'POST /api/compliance/erasure/request',
  },
  piiErase: {
    capability: 'erasure',
    feature: 'Erasing a data key',
    cli: 'nova pii erase SUBJECT_ID',
    route: 'POST /api/compliance/pii/erase',
  },
  assetRegister: {
    capability: 'registry_write',
    feature: 'Registering an asset',
    cli: 'nova register SPEC_FILE',
    route: 'POST /api/assets',
  },
  assetRegisterSuggested: {
    capability: 'registry_write',
    feature: 'Registering a suggested asset',
    cli: 'nova register SPEC_FILE',
    route: 'POST /api/assets/register-from-yaml',
  },
  assetPromote: {
    capability: 'registry_write',
    feature: 'Promoting an asset',
    cli: 'nova promote direct ASSET_REF --to STATUS',
    route: 'POST /api/assets/{asset_id}/promote',
  },
  assetEval: { capability: 'registry_write', feature: 'Running asset evals', route: 'POST /api/assets/{asset_id}/eval' },
  assetApprove: { capability: 'registry_write', feature: 'Recording an approval', route: 'POST /api/assets/{asset_id}/approve' },
  assetRollback: { capability: 'registry_write', feature: 'Rolling back an asset', route: 'POST /api/assets/{name}/rollback' },
  assetDelete: { capability: 'registry_write', feature: 'Deleting an asset', route: 'DELETE /api/assets/{name}/{version}' },
  captureLevelSet: {
    capability: 'policy_actions',
    feature: 'Choosing a capture level',
    cli: 'nova policy capture-level set --level LEVEL',
  },
  policyCheck: { capability: 'policy_actions', feature: 'Checking a policy' },
  policyTest: { capability: 'policy_actions', feature: 'Running policy tests', cli: 'nova policy test' },
  policySign: {
    capability: 'policy_actions',
    feature: 'Signing a policy',
    cli: 'nova policy sign --key KEY_PEM --cert CERT_PEM --proposer-subjects NAMES --approver-subjects NAMES',
    route: 'POST /api/policy/sign',
  },
  costAnalysis: { capability: 'cost_analysis', feature: 'Cost analysis' },
  // Read panels with their own route capability (serve/routers/version_contract.py).
  // No CLI equivalent is named where none produces the same view.
  forensicsTimeline: { capability: 'forensics_timeline', feature: 'Forensics timeline' },
  trustRadar: { capability: 'trust_surfaces', feature: 'Trust radar', cli: 'nova trust-radar --capsule CAPSULE_DIR' },
  redactionXray: {
    capability: 'trust_surfaces',
    feature: 'Redaction X-ray',
    cli: 'nova redaction-xray --capsule CAPSULE_DIR',
  },
  replayWorkspace: { capability: 'replay_workspace', feature: 'Replay workspace' },
  // Panels inside another view that read their own route. No `nova` command
  // prints either of them.
  runAggregates: { capability: 'analytics', feature: 'Run aggregates' },
  homeEvidence: { capability: 'evidence', feature: 'Evidence bundle counts' },
  backupStatus: { capability: 'backup_status', feature: 'Backup status' },
  // POST /api/query takes the same query document as `nova query --query-file`.
  queryPanel: { capability: 'query', feature: 'Query panel', cli: 'nova query --query-file QUERY_FILE' },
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
  const known = s.dashboardVersion !== 'unknown';
  const target = known ? `'novafabric>=${s.dashboardVersion}'` : 'novafabric';
  const newer = known
    ? `novafabric ${s.dashboardVersion}, the release this dashboard comes from`
    : 'the novafabric release this dashboard comes from';
  return {
    feature,
    reason: `${server} does not serve this view ("${f.capability}" is missing from its /api/version capability list); it is served by ${newer}.`,
    enable: `pip install --upgrade ${target}`,
    enableNote: 'on the server host, then restart nova serve',
    cli: f.cli,
  };
}
