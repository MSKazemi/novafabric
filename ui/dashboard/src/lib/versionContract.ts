/**
 * Version identity and API-contract diagnostics (#263, #283).
 *
 * The server reports, in `GET /api/version`, its novafabric release, the
 * dashboard API contract it speaks (`MAJOR.MINOR`) and the capabilities it
 * actually serves — read off its mounted routes, never claimed. This module
 * compares that with what this dashboard was built for and produces a
 * diagnosis the UI can explain in words: what differs, what still works, and
 * what to upgrade. It never blocks the dashboard and never invents a
 * capability: anything it cannot read is `unknown`, and `unknown` says nothing.
 *
 * Capabilities are the primary signal; the contract version only names a
 * breaking change (MAJOR) or an additive one (MINOR).
 */
import { useEffect, useRef, useState } from 'react';
import { api, getConnection, type ServerAccess, type ServerVersionInfo } from './api';

/**
 * The dashboard API contract this build was written against. Must equal
 * `info.x-nova-api-contract` in `api/openapi-dashboard.yaml` (generated from
 * the server's `API_CONTRACT_VERSION`) — a unit test and a pytest guard both
 * fail when one side moves without the other.
 */
export const DASHBOARD_API_CONTRACT = '1.13';

// Replaced at build time by astro.config.mjs (`vite.define`) with the
// `version` in pyproject.toml — the novafabric release this bundle ships in,
// not the internal npm package version.
declare const __NOVA_BUILD_VERSION__: string | undefined;

export const DASHBOARD_BUILD_VERSION: string =
  typeof __NOVA_BUILD_VERSION__ === 'string' && __NOVA_BUILD_VERSION__ ? __NOVA_BUILD_VERSION__ : 'unknown';

// Replaced at build time by astro.config.mjs with the sha256 over this bundle's
// build inputs (scripts/frontend-digest.mjs): it tells two builds of the same
// release apart. Not a secret, and not a digest of the emitted files.
declare const __NOVA_BUILD_DIGEST__: string | undefined;

export const DASHBOARD_BUILD_DIGEST: string =
  typeof __NOVA_BUILD_DIGEST__ === 'string' && /^[0-9a-f]{64}$/.test(__NOVA_BUILD_DIGEST__)
    ? __NOVA_BUILD_DIGEST__
    : 'unknown';

/**
 * The read operations that `nova serve --experimental --console-read` mounts. A command form offers Run
 * for each but the trust path check: it needs pinned public keys, which the form cannot send.
 */
const CONSOLE_READ_LABELS: Readonly<Record<string, string>> = {
  console_read_label_get: 'Asset label',
  console_read_label_list: 'Asset label list',
  console_read_label_history: 'Asset label history',
  console_read_label_status: 'Asset label status',
  console_read_prompt_get: 'Prompt version',
  console_read_prompt_history: 'Prompt history',
  console_read_prompt_diff: 'Prompt comparison',
  console_read_annotate_queue_list: 'Annotation queue list',
  console_read_annotate_queue_show: 'Annotation queue',
  console_read_comment_list: 'Comment list',
  console_read_eval_score_list: 'Score list',
  console_read_experiment_list: 'Experiment list',
  console_read_experiment_show: 'Experiment record',
  console_read_experiment_compare: 'Experiment comparison',
  console_read_jobs_list: 'Background job list',
  console_read_jobs_status: 'Background job',
  console_read_eval_score_config_list: 'Score config list',
  console_read_pricing_show: 'Model price',
  console_read_session_list: 'Session list',
  console_read_view_list: 'View file list',
  console_read_consent_verify: 'Consent check',
  console_read_hitl_context_verify: 'Decision context check',
  console_read_model_chain_verify: 'Model chain check',
  console_read_embodied_trajectory_verify: 'Trajectory chain check',
  console_read_science_lab_verify: 'Lab experiment check',
  console_read_science_receipt_verify: 'Reproducibility receipt check',
  console_read_science_instrument_show: 'Instrument records',
  console_read_science_lab_show: 'Lab experiment record',
  console_read_embodied_odd_show: 'Operating domain record',
  console_read_embodied_sim2real_show: 'Sim-to-real binding',
  console_read_embodied_sim2real_verify: 'Sim-to-real check',
  console_read_embodied_teleop_list: 'Teleoperation handoffs',
  console_read_embodied_timing_show: 'Clock timing record',
  console_read_safety_control_show: 'AI-control decisions',
  console_read_safety_signal_list: 'Alignment-risk signals',
  console_read_safety_tripwire_list: 'Fired tripwires',
  console_read_search: 'Run text search',
  console_read_session_show: 'Session turns',
  console_read_view_show: 'Saved view file',
  console_read_trend: 'Metric trend',
  console_read_mcp_card_show: 'MCP server card',
  console_read_preservation_reseal_verify: 'Re-seal record check',
  console_read_preservation_ltv_verify: 'Timestamp renewal chain check',
  console_read_ledger_status: 'Ledger chain heads',
  console_read_pii_status: 'PII encryption status',
  console_read_capture_ui_show: 'GUI action record',
  console_read_capture_ui_verify: 'GUI observation check',
  console_read_media_list: 'Media parts',
  console_read_provenance_show: 'Media provenance record',
  console_read_provenance_verify: 'Media provenance check',
  console_read_provenance_watermark_show: 'Watermark claims',
  console_read_memory_trace: 'Memory key trace',
  console_read_aibom_validate: 'AI-BOM check',
  console_read_eval_card_show: 'Eval card',
  console_read_eval_card_verify: 'Eval card check',
  console_read_eval_score_config_get: 'Score config',
  console_read_eval_score_config_show: 'Score config history',
  console_read_prompt_list: 'Prompt list',
  console_read_insights: 'Lineage graph report',
  console_read_energy_verify: 'Energy receipt check',
  console_read_ledger_verify: 'Ledger check',
  console_read_kg_query: 'Knowledge graph: agent',
  console_read_kg_audit: 'Knowledge graph audit',
  console_read_retention_status: 'Retention status',
  console_read_retention_plan: 'Retention preview',
  console_read_retention_explain: 'Retention of one run',
  console_read_trust_path_verify: 'Trust path check (experimental)',
};

/**
 * The checks of uploaded files that `--console-read` mounts too. No screen sends a file
 * to them yet, so no command form offers Run for one.
 */
const CONSOLE_UPLOAD_LABELS: Readonly<Record<string, string>> = {
  console_read_a2a_card_verify: 'A2A card check',
  console_read_assure_alarm_check: 'Regression alarm check',
  console_read_assure_impact_report: 'Model change impact report',
  console_read_assure_run_check: 'Assurance schedule check',
  console_read_passport_verify: 'Agent passport check',
  console_read_mcp_card_validate: 'MCP server card validation',
  console_read_eval_dataset_version_verify: 'Dataset version chain check',
  console_read_replay_equivalence_check: 'Replay equivalence check',
  console_read_insurance_sla_verify: 'SLA breach check',
  console_read_insurance_coverage_check: 'Coverage trigger check',
  console_read_assure_baseline_verify: 'Baseline pin check (experimental)',
  console_read_eval_suite_chain_verify: 'Suite provenance chain check (experimental)',
  console_read_safety_case_verify: 'Safety case check (experimental)',
  console_read_evidence_runai_verify: 'Run:ai statement check (experimental)',
};

const forConsoleReads = (value: string): Record<string, string> =>
  Object.fromEntries(
    Object.keys({ ...CONSOLE_READ_LABELS, ...CONSOLE_UPLOAD_LABELS }).map((name) => [name, value]),
  );

/**
 * Capabilities this dashboard knows, with the words shown to people. Every key
 * must be a key of `info.x-nova-capabilities` in `api/openapi-dashboard.yaml`
 * (unit-tested), i.e. a capability the server knows how to report.
 */
export const CAPABILITY_LABELS: Readonly<Record<string, string>> = {
  runs: 'Runs',
  registry: 'Registry',
  lineage: 'Lineage',
  evidence: 'Evidence bundles',
  evidence_cart: 'Evidence cart export',
  holds: 'Legal holds',
  alerts: 'Alerts',
  incidents: 'Incidents',
  analytics: 'Analytics',
  query: 'Query panel',
  saved_views: 'Saved views',
  dashboards: 'Dashboards',
  reports: 'Reports',
  forensics_timeline: 'Forensics timeline',
  trust_surfaces: 'Trust radar and redaction X-ray',
  replay_workspace: 'Replay workspace',
  backup_status: 'Backup status',
  doctor_extras: 'Optional-extras report',
  knowledge_graph: 'Knowledge graph',
  admin_tokens: 'Token issuing',
  seal_bypass: 'Seal SoD bypass',
  erasure: 'Data-subject erasure',
  registry_write: 'Asset registration and promotion',
  policy_actions: 'Policy actions',
  cost_analysis: 'Cost analysis',
  topology: 'Live topology',
  topology_live: '3D topology (TV-5)',
  ...CONSOLE_READ_LABELS,
  ...CONSOLE_UPLOAD_LABELS,
};

/**
 * The dashboard API contract (`MAJOR.MINOR`) in which each capability NAME first
 * appeared in `/api/version`. A server speaking an older contract cannot have
 * reported the name, so its absence there says nothing about the route: most of
 * them are older than their name. Every key of CAPABILITY_LABELS has an entry
 * (unit-tested).
 */
export const CAPABILITY_SINCE: Readonly<Record<string, string>> = {
  runs: '1.0',
  registry: '1.0',
  lineage: '1.0',
  evidence: '1.0',
  evidence_cart: '1.0',
  holds: '1.0',
  alerts: '1.0',
  incidents: '1.0',
  analytics: '1.0',
  query: '1.0',
  saved_views: '1.0',
  dashboards: '1.0',
  reports: '1.0',
  forensics_timeline: '1.0',
  trust_surfaces: '1.0',
  replay_workspace: '1.0',
  backup_status: '1.0',
  doctor_extras: '1.0',
  knowledge_graph: '1.0',
  topology: '1.0',
  topology_live: '1.0',
  admin_tokens: '1.9',
  seal_bypass: '1.9',
  erasure: '1.9',
  registry_write: '1.9',
  policy_actions: '1.9',
  cost_analysis: '1.9',
  ...forConsoleReads('1.9'),
  console_read_assure_baseline_verify: '1.10',
  console_read_eval_suite_chain_verify: '1.10',
  console_read_safety_case_verify: '1.10',
  console_read_evidence_runai_verify: '1.10',
  console_read_trust_path_verify: '1.11',
};

/**
 * Whether the server is certain to have no console read. The first release that mounts one
 * speaks contract 1.9, so for an older server an absent name is no silence about the route.
 */
export function lacksConsoleRead(capability: string, serverContract: unknown): boolean {
  return capability.startsWith('console_read_') && contractOlder(serverContract, '1.9') === true;
}

/** How to turn on a capability that depends on a `nova serve` flag. */
export const FLAG_HINTS: Readonly<Record<string, string>> = {
  topology: 'start nova serve with --topology',
  topology_live: 'start nova serve with --tv5 (or --topology)',
  ...forConsoleReads('start nova serve with --console-read'),
};

export function capabilityLabel(name: string): string {
  return CAPABILITY_LABELS[name] ?? name;
}

/** What one read of `/api/version` produced. */
export type VersionProbe =
  | { kind: 'ok'; info: ServerVersionInfo }
  /** 404: the server has no `/api/version` — it predates this contract. */
  | { kind: 'absent' }
  /** Network error, refusal, malformed body: nothing can be said. */
  | { kind: 'failed' };

export type ContractStatus =
  | 'compatible'
  | 'server-older'
  | 'server-newer'
  | 'incompatible'
  | 'unreported'
  | 'unknown';

export interface ContractDiagnosis {
  status: ContractStatus;
  dashboardVersion: string;
  dashboardContract: string;
  serverVersion: string | null;
  serverContract: string | null;
  buildSha: string | null;
  /** Capabilities the server serves, as reported. */
  served: string[];
  /** Capabilities this dashboard uses that the server does not serve (a release difference). */
  missing: string[];
  /**
   * Capabilities whose name is newer than the server's contract: it cannot say
   * whether it serves them, so they are not `missing`.
   */
  unreported: string[];
  /** Flag-dependent capabilities this server was not started with (configuration, not version). */
  notEnabled: string[];
  /** Capabilities the server serves that this dashboard does not know. */
  unknownToDashboard: string[];
  /**
   * Writes the server says this credential may not call. Null when it does not say
   * (an older server, an unreadable block): unknown, never "all allowed".
   */
  access: ServerAccess | null;
}

/** `MAJOR.MINOR` → numbers, or null when it is not that shape. */
export function parseContract(v: unknown): { major: number; minor: number } | null {
  if (typeof v !== 'string') return null;
  const m = /^(\d+)\.(\d+)$/.exec(v.trim());
  return m ? { major: Number(m[1]), minor: Number(m[2]) } : null;
}

/** Whether contract `a` is older than contract `b`; null when either is unreadable. */
export function contractOlder(a: unknown, b: unknown): boolean | null {
  const x = parseContract(a);
  const y = parseContract(b);
  if (!x || !y) return null;
  return x.major < y.major || (x.major === y.major && x.minor < y.minor);
}

const strings = (v: unknown): string[] | null =>
  Array.isArray(v) && v.every((x) => typeof x === 'string') ? (v as string[]) : null;

/** The `access` block when every part is readable, else null. */
function readAccess(v: unknown): ServerAccess | null {
  const a = v as Partial<ServerAccess> | null | undefined;
  if (!a || typeof a.held_scope !== 'string') return null;
  const refused: unknown = a.refused;
  if (!refused || typeof refused !== 'object' || Array.isArray(refused)) return null;
  if (!Object.values(refused).every((s) => typeof s === 'string')) return null;
  return { held_scope: a.held_scope, refused: refused as Record<string, string> };
}

/** Pure: the diagnosis for one probe. */
export function diagnoseContract(
  probe: VersionProbe,
  built: string = DASHBOARD_API_CONTRACT,
  known: readonly string[] = Object.keys(CAPABILITY_LABELS),
  dashboardVersion: string = DASHBOARD_BUILD_VERSION,
): ContractDiagnosis {
  const base: ContractDiagnosis = {
    status: 'unknown',
    dashboardVersion,
    dashboardContract: built,
    serverVersion: null,
    serverContract: null,
    buildSha: null,
    served: [],
    missing: [],
    unreported: [],
    notEnabled: [],
    unknownToDashboard: [],
    access: null,
  };
  if (probe.kind === 'failed') return base;
  if (probe.kind === 'absent') return { ...base, status: 'unreported' };

  const info = probe.info as Partial<ServerVersionInfo> | null;
  const server = parseContract(info?.api_contract);
  const mine = parseContract(built);
  const served = strings(info?.capabilities);
  // A body we cannot read is not evidence of anything.
  if (!info || !server || !mine || !served) return base;
  const flagDependent = strings(info.flag_dependent) ?? [];
  const absent = known.filter((c) => !served.includes(c) && !flagDependent.includes(c));
  const unnamed = (c: string) =>
    CAPABILITY_SINCE[c] !== undefined && contractOlder(info.api_contract, CAPABILITY_SINCE[c]) === true;

  const d: ContractDiagnosis = {
    ...base,
    serverVersion: typeof info.version === 'string' ? info.version : null,
    serverContract: info.api_contract ?? null,
    // A source checkout's git commit is not a build stamp: do not present it as one.
    buildSha:
      typeof info.build_sha === 'string' && info.build_sha !== 'unknown' && info.build_sha_source !== 'git'
        ? info.build_sha
        : null,
    served,
    missing: absent.filter((c) => !unnamed(c)),
    unreported: absent.filter(unnamed),
    notEnabled: known.filter((c) => !served.includes(c) && flagDependent.includes(c)),
    unknownToDashboard: served.filter((c) => !known.includes(c)),
    access: readAccess(info.access),
  };
  if (server.major !== mine.major) return { ...d, status: 'incompatible' };
  if (server.minor < mine.minor || absent.length > 0) return { ...d, status: 'server-older' };
  if (server.minor > mine.minor || d.unknownToDashboard.length > 0) return { ...d, status: 'server-newer' };
  return { ...d, status: 'compatible' };
}

/** Whether a diagnosis deserves the (non-blocking) notice. */
export function shouldNotify(d: ContractDiagnosis): boolean {
  return d.status !== 'compatible' && d.status !== 'unknown';
}

type ProbeEntry = { base: string; promise: Promise<VersionProbe>; settled?: VersionProbe };
let probeCache: ProbeEntry | null = null;

function currentBase(): string {
  try {
    return getConnection().base;
  } catch {
    /* no connection helper (a stubbed api): one shared cache entry */
    return '';
  }
}

/** One read of `/api/version` per server, shared by every caller. */
export function loadServerVersion(): Promise<VersionProbe> {
  const base = currentBase();
  if (!probeCache || probeCache.base !== base) {
    const entry: ProbeEntry = {
      base,
      promise: Promise.resolve()
        .then(() => api.serverVersion())
        .then(
          (info): VersionProbe => ({ kind: 'ok', info }),
          (e): VersionProbe => {
            // ServeApiError carries the HTTP status; read it by shape so a
            // stubbed api module (tests) cannot turn a 404 into a crash.
            if ((e as { status?: unknown } | null)?.status === 404) return { kind: 'absent' };
            // A transient failure must not stick: forget it so a later mount retries.
            if (probeCache === entry) probeCache = null;
            return { kind: 'failed' };
          },
        )
        .then((p) => {
          entry.settled = p;
          return p;
        }),
    };
    probeCache = entry;
  }
  return probeCache.promise;
}

/**
 * The cached answer for the current server, if one has already arrived —
 * synchronously, so a view mounted after the first read starts from it
 * instead of rendering once without it (no flash of a view the server does
 * not serve). `null` while nothing is known yet.
 */
export function peekServerVersion(): VersionProbe | null {
  const entry = probeCache;
  if (!entry || entry.base !== currentBase()) return null;
  return entry.settled ?? null;
}

/**
 * Read `/api/version` again, past the cache, for a server whose earlier answer
 * may no longer hold (lib/featureGate.ts re-reads when the page is shown again).
 * A readable answer or a 404 replaces the cached one; a failed read leaves the
 * cache as it was and is returned as `failed`, so the caller can call the cached
 * answer stale instead of forgetting it.
 */
export function refreshServerVersion(): Promise<VersionProbe> {
  const base = currentBase();
  return Promise.resolve()
    .then(() => api.serverVersion())
    .then(
      (info): VersionProbe => ({ kind: 'ok', info }),
      (e): VersionProbe =>
        (e as { status?: unknown } | null)?.status === 404 ? { kind: 'absent' } : { kind: 'failed' },
    )
    .then((p) => {
      if (p.kind !== 'failed' && currentBase() === base) {
        probeCache = { base, promise: Promise.resolve(p), settled: p };
      }
      return p;
    });
}

/** Test seam: forget the cached probe. */
export function resetServerVersionCache(): void {
  probeCache = null;
}

/**
 * Delays before re-reading `/api/version` after a failed read (network error,
 * refusal, malformed body). Bounded: after the last one the diagnosis stays
 * `unknown` until the component remounts — never an unbounded poll.
 */
export const PROBE_RETRY_DELAYS_MS: readonly number[] = [5_000, 30_000, 120_000];

/**
 * React hook: the diagnosis, or null while loading. A failed read is retried
 * after each of `retryDelaysMs` (one shared request per attempt via the cache);
 * a 404 or a readable answer is final.
 */
export function useContractDiagnosis(
  retryDelaysMs: readonly number[] = PROBE_RETRY_DELAYS_MS,
): ContractDiagnosis | null {
  const [d, setD] = useState<ContractDiagnosis | null>(() => {
    const known = peekServerVersion();
    return known ? diagnoseContract(known) : null;
  });
  // Keyed by value, so a caller passing a fresh array literal each render does
  // not restart the probe (which would turn the bounded retry into a loop).
  const delays = useRef(retryDelaysMs);
  delays.current = retryDelaysMs;
  const delaysKey = retryDelaysMs.join(',');
  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const attempt = (n: number) => {
      loadServerVersion().then((p) => {
        if (!live) return;
        setD(diagnoseContract(p));
        if (p.kind === 'failed' && n < delays.current.length) {
          timer = setTimeout(() => attempt(n + 1), delays.current[n]);
        }
      });
    };
    attempt(0);
    return () => {
      live = false;
      if (timer) clearTimeout(timer);
    };
  }, [delaysKey]);
  return d;
}
