/**
 * Typed fetch client for `nova serve --experimental`.
 *
 * The dashboard runs in the browser. localStorage holds the server URL and the
 * page key of a cookie session, never a token (`browserSession.ts`); a token
 * that has no cookie session is held in memory and sent as an
 * `Authorization: Bearer` header on every `fetch()` (never in the URL, #278).
 * The local server is treated as untrusted enough to validate Host headers
 * (handled server-side).
 *
 * All endpoints are read-only in v0.7 (Layer A per ADR-0027). Mutating
 * endpoints land in v0.8 / v0.9.
 */

import { sendRequest } from './sendRequest';
import type {
  DashboardApplyResponse,
  DashboardDetailResponse,
  DashboardListResponse,
  DashboardValidateResponse,
  DashboardWriteRequest,
  WidgetDataResponse,
  UnusableCapsules,
} from './dashboardTypes';
import type {
  FilterParseResponse,
  FilterRunsResponse,
  FilterSuggestResponse,
  VersionAccess,
  VersionContractResponse,
} from './apiTypes.gen';
import type { SigstoreTrust } from '../components/dashboard/tabs/seal/sigstoreTrust';
import { isCookieSession, queryString, withBearer } from './bearer';
import { bodyMessage } from './bodyMessage';
import { DIFF_PAGE_ITEMS } from './diffPage';
import { readFilterRuns } from './readFilterRuns';
import { drawableRun } from './runUtils';
import { forgetInputs, forgetWork } from './signOutMemory';

/** The stored connection. The topology viewer reads the same keys (packages/nova-dashboard/src/auth/serveToken.ts). */
export const TOKEN_KEY = 'novafabric.serve-token';
export const BASE_KEY = 'novafabric.serve-base';

/**
 * ADR-0234 D2 verdict, as every aggregate endpoint sends it. A refusal carries
 * no `value` at all — render `reason` and `remedy`, never a number.
 */
export interface AggregateVerdict {
  computable: boolean;
  value?: unknown;
  condition?: 'source_unavailable' | 'tenant_unsafe_store' | 'truncated_source' | 'unpushable_filter' | 'absent_contributor' | null;
  reason?: string;
  remedy?: string;
  notes?: Record<string, unknown>;
}

export interface AnalyticsBucket {
  bucket: string;
  run_count: number;
  failed_count: number;
  model_call_count: number;
  tool_call_count: number;
  duration_ms_p50: number | null;
  duration_ms_p95: number | null;
  duration_ms_max: number | null;
  /** How many runs the percentiles rest on (absent durations are skipped). */
  duration_samples?: number;
}

export interface AnalyticsSummary {
  buckets: AnalyticsBucket[];
  /** `null` when `aggregate` refuses — absent is not zero (ADR-0234 D2). */
  totals: {
    run_count: number;
    failed_count: number;
    model_call_count: number;
    tool_call_count: number;
  } | null;
  since: string | null;
  until: string | null;
  aggregate?: AggregateVerdict;
  /** Runs in the totals whose seal does not verify; absent when there is none. */
  seal_invalid_count?: number;
  /** Sealed runs in the totals that were not checked; absent when there is none. */
  seal_unchecked_count?: number;
  /** Runs in the totals that may lack call records; absent when there is none. */
  runs_with_capture_gaps?: number;
  /** Runs in the totals that were not checked for that; absent when there is none. */
  capture_gaps_unchecked_runs?: number;
}

// P4 dashboard query panel — POST /api/query (ADR-0129 read surface).
export interface QueryPanelResult {
  schema_version: string;
  generated_at: string;
  query: Record<string, unknown>;
  time_window: { since: string; until: string };
  columns: string[];
  rows: Array<Record<string, unknown>>;
  row_count: number;
  truncated: boolean;
  /** Why rows are missing, and what to do about it. Sent only when they are. */
  truncated_reasons?: string[];
  /** What the score figures do not say. Sent only when there is something to say. */
  score_caveats?: string[];
  index: { engine: string; built_at: string; capsule_count: number };
  unusable_capsules?: UnusableCapsules;
  cli_equivalent: string;
}

// ADR-0232 D4 — Runs saved views are ADR-0130 `nova view` files.
export interface RunsViewState {
  f: string;
  scope: 'node' | 'root' | 'tree';
  since: string;
  until: string;
  status: string;
  sort: 'newest' | 'oldest' | 'longest' | 'shortest';
}

export interface ServerSavedView {
  view_id: string;
  name: string;
  description: string | null;
  tags: string[];
  query: Record<string, unknown>;
  created_at: string;
  updated_at: string | null;
  view_hash: string;
  /** The Runs-view state this view reproduces, or null (see the reason). */
  dashboard: RunsViewState | null;
  dashboard_unavailable_reason: string | null;
  cli_equivalent: string;
}

// ADR-0192 operational alerts (read model for the dashboard).
export type AlertOutcome =
  | 'emitted'
  | 'delivered'
  | 'failed'
  | 'dropped'
  | 'deduped'
  | 'no-endpoint';
export type AlertSeverity = 'info' | 'warning' | 'critical';

export interface AlertRow {
  id: string;
  timestamp: string;
  event_type: string;
  severity: AlertSeverity | null;
  subject: string;
  outcome: AlertOutcome;
  endpoint_id: string | null;
  attempts: number;
  /** Issue #276 (today only `ops.seal.verify_failed`; null when not recorded, absent from
   *  older servers, never derived from `subject`): the directory that failed verification. */
  capsule_dir?: string | null;
  /** Issue #276: the run id the FAILED capsule's own capsule.yaml names. UNVERIFIED — the
   *  seal that failed no longer vouches for that manifest, so a tampered capsule can name
   *  any run. Never treat it as the alert's subject. */
  claimed_run_id?: string | null;
  /** Issue #276: first evidence file the seal no longer matches (file granularity, #74). */
  first_divergence?: AlertFirstDivergence | null;
  /** Issue #276: which run of this server's store `capsule_dir` is now. Null when the alert
   *  records no directory; absent from servers that do not look it up. */
  failed_run?: AlertFailedRun | null;
}

export interface AlertFailedRun {
  /** `held`: `GET /api/runs/{run_id}` serves exactly the directory that failed. */
  state: 'held' | 'missing' | 'outside_store' | 'not_linkable' | 'unreadable';
  /** The directory's name; set only for `held`. */
  run_id: string | null;
}

export interface AlertFirstDivergence {
  path: string;
  reason: string;
  stream: string | null;
  divergent_files: number | null;
}

export interface AlertsRecentResult {
  alerts: AlertRow[];
  total: number;
  alerting_configured: boolean;
  /** True when the server's read ran out before the start of an alert log. */
  truncated?: boolean;
  /** Lines of the alert logs the server read and skipped because it could not parse them. */
  unreadable_lines?: number;
}

// ADR-0193 API keys (read-only view for the admin console; never secrets/hashes).
export type ApiKeyStatus = 'active' | 'revoked' | 'expired';

export interface ApiKeyRow {
  key_id: string;
  owner: string;
  roles: string[];
  workspace: string | null;
  created_at: string;
  expires_at: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
  status: ApiKeyStatus;
}

export interface AdminApiKeysResult {
  keys: ApiKeyRow[];
  total: number;
  /** True when `keys` holds fewer than `total`. */
  truncated?: boolean;
}

export interface RunSummary {
  run_id: string;
  status: string | null;
  created_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  exit_code: number | null;
  model_call_count: number;
  tool_call_count: number;
  mutating_tool_count: number;
  command: string[];
  novafabric_version: string | null;
  capsule_path: string;
  /** #273: present (true) only when the capture stopped before its final manifest
   *  (`metadata.capture_incomplete`); absent means not flagged, never "verified". */
  capture_incomplete?: boolean;
  /** Present only when the capture says something was not recorded (fixed words,
   *  e.g. `wire_capture: unavailable`): a call count of 0 is then not "no call". */
  capture_gaps?: Record<string, string>;
  /** Present (true) only when the capsule carries a seal; redaction is then refused. */
  sealed?: boolean;
  unsealed?: boolean;
  /** Present (true) only when the capsule carries a seal that does not verify;
   *  `sealed` is then absent. Run list, search and filter answers. */
  seal_invalid?: boolean;
}

// ---------- filter bar (ADR-0232 D1/D3, ADR-0233) ----------

// The wire shapes are generated from the server's schema (scripts/gen_dashboard_types.py).
export type FilterParseResult = FilterParseResponse;

/** Only `items` is named here: the server declares run summaries as plain objects. */
export interface FilterRunsResult extends Omit<FilterRunsResponse, 'items'> {
  items: RunSummary[];
}

/** `truncated`: more values exist than were returned. The two optional fields are sent
 *  only when runs were left out of `values`. */
export type FilterSuggestResult = FilterSuggestResponse;

/** The DSL's filterable dimensions (query/model.py DIMENSIONS). */
export const FILTER_DIMENSIONS = [
  'asset', 'deployment_environment', 'variant', 'log_level', 'model', 'model_id', 'status', 'tag',
] as const;

export interface CapsuleFileMeta {
  name: string;
  size_bytes: number;
}

/** Body of `POST /api/runs/{run_id}/scores` (schemas/score-submission-request). */
export interface ScoreSubmission {
  name: string;
  value: number | boolean | string;
  value_type: 'numeric' | 'boolean' | 'categorical';
  source: 'human' | 'heuristic' | 'code' | 'judge';
  evaluator_id: string;
  subject: string;
  subject_kind: 'span' | 'capsule';
  eval_card_digest: string;
  score_id?: string;
  supersedes?: string;
}

export interface FullCapsule {
  run_id: string;
  capsule_path: string;
  /** False when the capsule directory is missing on disk and only indexed
   *  metadata (manifest) is available — sub-file lists will be empty. */
  capsule_available?: boolean;
  manifest: Record<string, unknown>;
  trace: Array<Record<string, unknown>>;
  model_calls: Array<Record<string, unknown>>;
  /** ADR-0305: HTTP attempts the wire hook recorded inside an SDK call, kept as
   *  evidence and excluded from `model_calls`. Absent from metadata-only answers. */
  transport_model_calls?: Array<Record<string, unknown>>;
  tool_calls: Array<Record<string, unknown>>;
  lineage: Array<Record<string, unknown>>;
  assets: Array<Record<string, unknown>>;
  inputs: CapsuleFileMeta[];
  outputs: CapsuleFileMeta[];
  /** Record lines the server could not read, per file; absent when all were read. */
  unparsed_lines?: Record<string, number>;
  /** What the server found wrong with the capsule (a seal that does not verify); absent when nothing. */
  findings?: Array<{ code: string; message: string }>;
  /** #273: true when the capture stopped before its final manifest (as on RunSummary). */
  capture_incomplete?: boolean;
  /** As on the run summary. */
  capture_gaps?: Record<string, string>;
  /** Sent for a read with `limit`/`offset` (ADR-0339): how many records each list has in
   *  all. Absent from a whole read, and from a server that does not page: all is here. */
  page?: { offset: number; limit: number | null; totals: Record<string, number> };
}

export interface AssetSummary {
  id: string;
  name: string;
  version: string;
  asset_type: string;
  status: string;
  created_at: string;
  promoted_at: string | null;
  git_commit_sha: string | null;
  /** Recorded eval results; sent by the asset list. */
  eval_results_total?: number;
}

export interface AssetDetail extends AssetSummary {
  spec_json?: string;
  eval_results: Array<{ suite_name: string; passed: boolean; score: string; run_at: string }>;
}

export interface LineageRecord {
  node_id: string;
  kind: string;
  ref: string;
  payload: string;
}

/** One row of /api/lineage/time-travel: an edge with both endpoints, not a node. */
export interface TimeTravelEdge {
  edge_id: string;
  edge_type: string;
  confidence: number;
  created_at: string;
  source_node_id: string;
  source_kind: string;
  source_ref: string;
  target_node_id: string;
  target_kind: string;
  target_ref: string;
}

export interface CapsuleTreeNode {
  run_id: string;
  status: string;
  capsule_role: string;
  is_synthetic: boolean;
  seal_invalid?: boolean;
  children: CapsuleTreeNode[];
}

export interface RedactionFinding {
  finding_id: string;
  rule_id: string;
  rule_version: string;
  pack: string;
  severity: 'critical' | 'high' | 'medium' | 'low' | 'info';
  target_kind: string;
  target_ref: string;
  byte_offset: number;
  byte_length: number;
  match_hash: string;
  redaction_strategy: string;
  replacement: string;
}

export interface RedactionTarget {
  kind: string;
  ref: string;
  bytes_scanned: number;
  findings_count: number;
  skipped: boolean;
  binary: boolean;
  hash_before_redaction: string;
  hash_after_redaction: string;
}

/** `GET /v1/kg/audit`. `ok` says the server answered; `store_health` says the graph could be read. */
export interface KgAudit {
  ok: boolean;
  store_health?: string;
  error?: string;
  note?: string;
  /** Counts per node table (`node_agent_count`) and per edge table (`edge_calls_count`). */
  [count: `node_${string}_count`]: number | undefined;
  [count: `edge_${string}_count`]: number | undefined;
  /** Edges with a call count of zero, per edge table. */
  zero_call_count_edges?: Record<string, number>;
  issues?: string[];
}

export interface RedactionProof {
  schema_version: string;
  proof_id: string;
  capsule_run_id: string;
  created_at: string;
  scanner: { name: string; version: string; engine: string; engine_version: string };
  packs: Array<{ name: string; version: string; rules_count: number; rules_hash: string }>;
  targets: RedactionTarget[];
  findings_count: { total: number; by_severity: Record<string, number> };
  findings: RedactionFinding[];
  bytes_scanned: number;
  bytes_redacted: number;
  chain_hash: string;
  /** Added by the server when it reads the proof; never part of the file. */
  proof_not_covered_by_seal?: boolean;
  seal_status?: string;
  seal_reason?: string;
}

/** A version a refused automatic rollback lists as one that can be named. */
export interface RollbackVersion {
  version: string;
  /** null: the status history does not say how it left production. */
  archived_by_operator: boolean | null;
}

/** One edge the anomaly scan ranks as unusual (`POST /api/kg/detect`). */
export interface KgAnomalyFinding {
  finding_id: string;
  /** `spkg:edge:<source>-><target>`. */
  subject_ref: string;
  score: number;
  method?: string;
  detector_id?: string;
  explanation?: { attack_technique_id?: string; rationale?: string };
}

/** `ok: false` with `error` and `note` when the server lacks an optional extra. */
interface KgAnalysisRefusal {
  ok: boolean;
  error?: string;
  note?: string;
}

export interface KgDetectAnswer extends KgAnalysisRefusal {
  count?: number;
  findings?: KgAnomalyFinding[];
  capsule_path?: string;
}

export interface KgAttackPathAnswer extends KgAnalysisRefusal {
  from_entity?: string;
  to_entity?: string;
  max_depth?: number;
  path_found?: boolean;
  hops?: number | null;
  /** Entities of the request that the lineage does not name. */
  unknown_entities?: string[];
}

export interface KgBlastRadiusAnswer extends KgAnalysisRefusal {
  entity?: string;
  direction?: 'upstream' | 'downstream';
  max_depth?: number;
  entity_known?: boolean;
  /** The search stopped at `max_depth` with more beyond it. */
  truncated?: boolean;
  count?: number;
  entities?: Array<{ kind: string; ref: string }>;
}

export class ServeApiError extends Error {
  /** `body`: the refusal's JSON body, when a caller needs more of it than the message. */
  constructor(public status: number, message: string, public retryAfterS?: number, public body?: unknown) {
    super(message);
    this.name = 'ServeApiError';
  }
}

/** `Retry-After` in whole seconds; undefined when absent or given as a date. */
function retryAfterSeconds(headers: Headers | undefined): number | undefined {
  const value = headers?.get('retry-after')?.trim();
  return value && /^\d+$/.test(value) ? Number(value) : undefined;
}

/**
 * How long the connect probes and the doctor panel wait for an answer. `fetch`
 * has no deadline of its own that a page can rely on, so without this a server
 * that accepts a connection and never answers is never reported.
 */
export const SERVE_DEADLINE_MS = 30_000;
// The token check reads /api/runs, which on a large store with no run cache reads every
// capsule before answering. Such a server is slow, not gone, so it gets longer.
export const TOKEN_CHECK_DEADLINE_MS = 300_000;
// A replay POST answers only when the server-side replay has finished (#269). A
// forensic replay re-runs the workload, so it gets the slow-server bound, not the
// probe one. Giving up here does not stop the replay on the server.
export const REPLAY_DEADLINE_MS = 300_000;

export class ServeTimeoutError extends Error {
  constructor(ms: number = SERVE_DEADLINE_MS) {
    super(`the server did not answer within ${ms / 1000} s`);
    this.name = 'TimeoutError';
  }
}

/** Run a request, headers and body, under a deadline. */
async function withDeadline<T>(
  run: (signal: AbortSignal) => Promise<T>,
  ms: number = SERVE_DEADLINE_MS,
): Promise<T> {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(new ServeTimeoutError(ms)), ms);
  try {
    return await run(abort.signal);
  } catch (e) {
    // A status that did arrive says more than the deadline that followed it.
    if (abort.signal.aborted && !(e instanceof ServeApiError)) throw new ServeTimeoutError(ms);
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * A token that has no cookie session (a server on another origin, say), for this
 * page only: in storage it would outlive the page. It lasts while the stored server
 * URL is its own, so disconnecting in another tab forgets it here too.
 */
let held: { token: string; base: string } | null = null;

function getCfg(): { token: string | null; base: string } {
  if (typeof localStorage === 'undefined') return { token: null, base: 'http://127.0.0.1:4321' };
  const base = localStorage.getItem(BASE_KEY) ?? 'http://127.0.0.1:4321';
  const stored = localStorage.getItem(TOKEN_KEY);
  if (stored && !isCookieSession(stored)) {
    // An earlier version stored the token itself: take it out.
    localStorage.removeItem(TOKEN_KEY);
    localStorage.setItem(BASE_KEY, base);
    held = { token: stored, base };
  }
  if (held && localStorage.getItem(BASE_KEY) !== held.base) held = null;
  return held ? { ...held } : { token: localStorage.getItem(TOKEN_KEY), base };
}

/** Only a cookie session is stored; a token is held in memory. */
export function setConnection(token: string, base: string): void {
  const server = base.replace(/\/$/, '');
  localStorage.setItem(BASE_KEY, server);
  if (isCookieSession(token)) {
    held = null;
    localStorage.setItem(TOKEN_KEY, token);
  } else {
    held = { token, base: server };
    localStorage.removeItem(TOKEN_KEY);
  }
}

export function clearConnection(): void {
  held = null;
  forgetInputs();
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(BASE_KEY);
}

export function getConnection(): { token: string | null; base: string } {
  return getCfg();
}

/** Written and removed at once: tells other tabs a Disconnect from a session that ran out. */
const DISCONNECT_KEY = 'novafabric.disconnected';

/** Disconnect: forget the connection and what was worked on, here and in other tabs. */
export function disconnect(): void {
  forgetWork();
  try {
    localStorage.setItem(DISCONNECT_KEY, '1');
    localStorage.removeItem(DISCONNECT_KEY);
  } catch { /* other tabs still see the connection go */ }
  clearConnection();
}

/** Written and removed at once: tells other tabs that another token signed in here. */
const SIGN_IN_CHANGED_KEY = 'novafabric.sign-in-changed';

/**
 * Store a sign-in that replaced a live one with another token: what was worked on
 * under the earlier one is forgotten, and other tabs start again.
 */
export function replaceSignIn(token: string, base: string): void {
  forgetWork();
  setConnection(token, base);
  try {
    localStorage.setItem(SIGN_IN_CHANGED_KEY, '1');
    localStorage.removeItem(SIGN_IN_CHANGED_KEY);
  } catch { /* other tabs keep their view until it is reloaded */ }
}

/** `elsewhere`: another tab ended the connection; otherwise the server refused it. */
type Listener = (elsewhere: boolean) => void;
const listeners: Set<Listener> = new Set();

/** Subscribe to auth-state changes (e.g. 401 → cleared). DashboardApp uses this to bounce back to ConnectPanel. */
export function onAuthChange(fn: Listener): () => void {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}

function emitAuthChange(elsewhere = false): void {
  for (const fn of listeners) {
    try { fn(elsewhere); } catch { /* ignore */ }
  }
}

/**
 * End this tab's view when another tab ends the connection both use; until then it
 * went on showing what it had read. When another tab signs in with another token,
 * load the page again: nothing read under the earlier one stays. Returns the
 * function that stops following.
 */
export function followOtherTabs(reload: () => void = () => window.location.reload()): () => void {
  const onStorage = (e: StorageEvent) => {
    if (e.storageArea !== localStorage) return;
    if (e.key === DISCONNECT_KEY && e.newValue !== null) forgetWork();
    // A tab that holds its own token in memory did not sign in with the cookie.
    if (e.key === SIGN_IN_CHANGED_KEY && e.newValue !== null && !held) {
      forgetWork();
      reload();
    }
    // A null key is `localStorage.clear()`.
    if ((e.key === BASE_KEY || e.key === null) && localStorage.getItem(BASE_KEY) === null) {
      clearConnection();
      emitAuthChange(true);
    }
  };
  window.addEventListener('storage', onStorage);
  return () => window.removeEventListener('storage', onStorage);
}

/** The route asked whether a credential is still good: authenticated, and cheap. */
const SESSION_PROBE_PATH = '/api/version';
/** Probes in flight, one per connection: failures that arrive together share it. */
const sessionProbes = new Map<string, Promise<boolean>>();

/** What the probe was answered with; `undefined` when no answer came. */
async function probeStatus(token: string, base: string): Promise<number | undefined> {
  try {
    const res = await withDeadline((signal) =>
      sendRequest(`${base}${SESSION_PROBE_PATH}`, withBearer(token, { signal })));
    return res.status;
  } catch {
    return undefined;
  }
}

/** For a request the server already refused with 401. */
async function credentialRefused(token: string, base: string): Promise<boolean> {
  const status = await probeStatus(token, base);
  // 404: a server without the probe route cannot be asked, so the first 401 stands.
  return status === 401 || status === 404;
}

/**
 * Whether the server refuses the stored credential now, asked without ending anything:
 * for a background read that must not be what ends the sign-in.
 */
export async function signInRefused(): Promise<boolean> {
  const { token, base } = getCfg();
  // No request was refused yet, so a server without the probe route refuses nothing here.
  return token ? (await probeStatus(token, base)) === 401 : true;
}

/**
 * A request answered 401. One route's 401 does not end the session: the stored
 * connection is cleared, and the app told, only when the probe is refused as well.
 * Outside this file, call `authedFetch()` (lib/authedFetch.ts) instead.
 */
export async function refused401(token: string, base: string): Promise<ServeApiError> {
  const key = `${base} ${token}`;
  let probe = sessionProbes.get(key);
  if (!probe) {
    probe = credentialRefused(token, base).then((refused) => {
      const now = getCfg();
      // The connection may have been replaced while the probe was out.
      if (refused && now.token === token && now.base === base) {
        clearConnection();
        emitAuthChange();
      }
      return refused;
    }).finally(() => sessionProbes.delete(key));
    sessionProbes.set(key, probe);
  }
  return new ServeApiError(401, (await probe)
    ? 'session expired — reconnect with the current token from the terminal'
    : 'the server refused this request (HTTP 401); you are still signed in');
}

async function request<T>(
  path: string,
  query: Record<string, unknown> = {},
  signal?: AbortSignal,
  cache?: RequestCache,
): Promise<T> {
  const { token, base } = getCfg();
  if (!token) throw new ServeApiError(401, 'no token configured — connect first');
  // An absent value is absent, not the string "undefined" (a default Cost view asked for run
  // "undefined" and showed $0 — review frontend-dashboard-07).
  const params = new URLSearchParams(
    Object.fromEntries(
      Object.entries(query)
        .filter(([, v]) => v !== undefined && v !== null)
        .map(([k, v]) => [k, String(v)]),
    ),
  );
  const res = await sendRequest(
    `${base}${path}${queryString(params, path.includes('?') ? '&' : '?')}`,
    withBearer(token, { signal, cache }),
  );
  if (res.status === 401) throw await refused401(token, base);
  if (!res.ok) {
    let message = `${res.status} ${res.statusText}`;
    let refusal: unknown;
    try {
      refusal = await res.json();
      message = bodyMessage(refusal, message);
    } catch {
      /* ignore */
    }
    throw new ServeApiError(res.status, message, retryAfterSeconds(res.headers), refusal);
  }
  return res.json() as Promise<T>;
}

async function postJson<T>(path: string, body: unknown, signal?: AbortSignal): Promise<T> {
  const { token, base } = getCfg();
  if (!token) throw new ServeApiError(401, 'no token configured — connect first');
  const res = await sendRequest(`${base}${path}`, withBearer(token, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  }));
  if (res.status === 401) throw await refused401(token, base);
  if (!res.ok) {
    let message = `${res.status} ${res.statusText}`;
    let refusal: unknown;
    try {
      refusal = await res.json();
      message = bodyMessage(refusal, message);
    } catch { /* ignore */ }
    throw new ServeApiError(res.status, message, retryAfterSeconds(res.headers), refusal);
  }
  return res.json() as Promise<T>;
}

/**
 * An action's answer, or a rejection with the server's reason when a 200 body says
 * `ok: false`: for the callers that announce success once the promise resolves.
 */
async function accepted<T extends object>(answer: Promise<T>): Promise<T> {
  const body = await answer;
  if ((body as { ok?: unknown } | null)?.ok === false) {
    throw new ServeApiError(200, bodyMessage(body as Record<string, unknown>, 'the server answered ok: false'));
  }
  return body;
}

/** A replay POST's answer once it has been checked: always `ok: true` with a result. */
export interface ReplayPostResponse {
  ok: true;
  result: Record<string, unknown>;
}

/**
 * POST a replay under REPLAY_DEADLINE_MS (#269). A 200 body of `{ ok: false, error }`
 * is a refusal, not a result, and rejects with the server's reason, as the replay
 * workspace already reads it; so does a body without a result object. Past the
 * deadline it rejects with ServeTimeoutError, which says nothing about the replay
 * itself: it may still be running on the server.
 */
async function postReplay(path: string, confirmed: boolean): Promise<ReplayPostResponse> {
  const body = await withDeadline(
    signal => postJson<unknown>(path, { confirmed }, signal),
    REPLAY_DEADLINE_MS,
  );
  const b = body && typeof body === 'object' ? (body as Record<string, unknown>) : null;
  if (b?.ok === false) throw new ServeApiError(200, bodyMessage(b, 'the server answered ok: false'));
  const result = b?.result;
  if (!result || typeof result !== 'object' || Array.isArray(result)) {
    throw new ServeApiError(200, 'the server sent no replay result');
  }
  return { ok: true, result: result as Record<string, unknown> };
}

/** ADR-0239 evidence-cart export result (experimental). */
export interface CartExportOk {
  ok: true;
  bundle_path: string;
  bundle_sha256: string;
  size_bytes: number;
  item_count: number;
  capsule_count: number;
  unresolved: Array<Record<string, unknown>>;
  contains_held_evidence: boolean;
  legal_holds: string[];
  audit_entry_hash: string;
  key_autogenerated: boolean;
  cli_verify: string;
}

/** What an export of the cart would sign and create (experimental). Nothing is written. */
export interface CartPreviewOk {
  ok: true;
  exportable: boolean;
  signing_key: { action: 'use' | 'create'; key_id: string | null; path: string; public_key_path: string };
  creates: Array<{ path: string; what: string }>;
  appends_to: Array<{ path: string; what: string }>;
  capsules: Array<{
    ref: string;
    run_id: string | null;
    capsule_hash: string | null;
    /** Predicate types of the statements signed for this capsule. */
    statements: string[];
    /** Files the seal does not cover: named in the bundle, not carried. */
    left_out: string[];
    problem: string | null;
  }>;
  bundle_statements: string[];
  unresolved: CartExportFailure['unresolved'];
  legal_holds: string[];
  legal_hold_status_unknown_count: number;
  not_checked: string[];
  /** Sent back unchanged with the export, which refuses to sign anything else. */
  expect: Record<string, unknown>;
}

export interface CartExportFailure {
  ok: false;
  status: number;
  /** Machine-readable error (`unresolved_items`, `preview_outdated`, …) when the server sent one. */
  error: string | null;
  message: string;
  remedy: string | null;
  unresolved: Array<{ kind: string; ref: string; unresolved_reason?: string }>;
  /** `preview_outdated`: what differs from the preview. */
  changed?: string[];
}

/**
 * POST the session cart. Unlike `postJson`, a refusal is returned rather than
 * thrown, because its body carries what the UI must show: the per-item
 * unresolved list (409) or the audit refusal (503).
 */
async function postCart<T extends { ok: true }>(
  what: 'export' | 'preview', body: unknown,
): Promise<T | CartExportFailure> {
  const { token, base } = getCfg();
  if (!token) throw new ServeApiError(401, 'no token configured — connect first');
  const res = await sendRequest(`${base}/api/evidence/cart/${what}`, withBearer(token, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  }));
  if (res.status === 401) throw await refused401(token, base);
  let payload: Record<string, unknown> = {};
  try { payload = (await res.json()) as Record<string, unknown>; } catch { /* empty body */ }
  if (res.ok) return { ...payload, ok: true } as unknown as T;
  const detail = payload.detail;
  return {
    ok: false,
    status: res.status,
    error: typeof payload.error === 'string' ? payload.error : null,
    message: typeof detail === 'string' ? bodyMessage(payload, detail) : `${res.status} ${res.statusText}`,
    remedy: typeof payload.remedy === 'string' ? payload.remedy : null,
    unresolved: Array.isArray(payload.unresolved)
      ? (payload.unresolved as CartExportFailure['unresolved'])
      : [],
    changed: Array.isArray(payload.changed) ? payload.changed.map(String) : [],
  };
}

async function deleteRequest<T>(path: string, query: Record<string, string> = {}): Promise<T> {
  const { token, base } = getCfg();
  if (!token) throw new ServeApiError(401, 'no token configured — connect first');
  const params = new URLSearchParams(query);
  const res = await sendRequest(`${base}${path}${queryString(params)}`, withBearer(token, { method: 'DELETE' }));
  if (res.status === 401) throw await refused401(token, base);
  if (!res.ok) {
    let message = `${res.status} ${res.statusText}`;
    try {
      message = bodyMessage(await res.json(), message);
    } catch { /* ignore */ }
    throw new ServeApiError(res.status, message);
  }
  return res.json() as Promise<T>;
}

/** `rebuild_source` of `GET /api/storage/stats`; `backend` is null for a name the server does not know. */
export interface RebuildSource {
  configured: boolean;
  backend: string | null;
}

/** `GET /api/version` (#263): release, API contract and served capabilities.
 *  Read through lib/versionContract.ts; absent (404) on servers that predate it. A
 *  `build_sha_source` of `git` is a source checkout's commit, not a release build. */
export type ServerVersionInfo = VersionContractResponse;

/** `refused`: `"METHOD /path/{template}"` of a mounted write → the scope it needs. */
export type ServerAccess = VersionAccess;

export async function ping(base: string): Promise<{ ok: boolean; version: string }> {
  return withDeadline(async (signal) => {
    const res = await sendRequest(`${base.replace(/\/$/, '')}/api/health`, { signal });
    if (!res.ok) throw new ServeApiError(res.status, 'health check failed');
    return res.json();
  });
}

/** Validate a token against an authenticated endpoint. Used at connect time to catch
 *  wrong/stale tokens before the user sees a 401 in some other tab. */
export async function validateToken(base: string, token: string): Promise<void> {
  await withDeadline(async (signal) => {
    const res = await sendRequest(`${base.replace(/\/$/, '')}/api/runs`, withBearer(token, { signal }));
    if (res.status === 401) throw new ServeApiError(401, 'token rejected');
    if (!res.ok) throw new ServeApiError(res.status, `validation failed: ${res.statusText}`);
  }, TOKEN_CHECK_DEADLINE_MS);
}

export interface EvidenceSummary {
  bundle_id: string;
  run_id: string;
  timestamp: string;
  size_bytes: number;
  verified: boolean;
  /** The runs whose signatures verified; `run_id` is the bundle id unless this holds exactly one. */
  run_ids?: string[];
}

export interface EvidenceDetail {
  bundle_id: string;
  run_id: string;
  timestamp: string;
  size_bytes: number;
  manifest: Record<string, unknown>;
  dsse_statement: Record<string, unknown>;
  dsse_envelope: Record<string, unknown>;
  signing_key_fingerprint: string | null;
  files: Array<{ path: string; size_bytes: number }>;
  /** Below `admin`: how many hidden files the server left out. Absent when none. */
  withheld_files?: number;
}

/** `POST /api/evidence/{bundle_id}/download-ticket`. `download_url` is server-relative. */
export interface EvidenceDownloadTicket {
  ticket: string;
  bundle_id: string;
  expires_in: number;
  download_url: string;
}

export interface VerifyResult {
  bundle_id: string;
  run_id: string;
  valid: boolean;
  signature_ok: boolean;
  timestamp_ok: boolean | null;
  // ADR-0297 Am.2: only 'anchored' (tsa_ca_certs) is trusted time.
  timestamp_trust?: 'anchored' | 'unanchored' | 'absent' | 'invalid';
  log_integrity_ok: boolean | null;
  seal_available: boolean;
  errors: string[];
  // M11: the same recipe as `nova verify <bundle>.zip`. `valid` proves consistency;
  // only signer_trust === 'anchored' proves the signer is an operator-trusted key.
  manifest_hash_ok?: boolean;
  artifacts_ok?: boolean;
  complete?: boolean;
  no_extras?: boolean;
  subjects_ok?: boolean;
  attestations_verified?: number;
  signer_trust?: 'anchored' | 'unanchored' | 'untrusted' | 'none';
  signer_fingerprints?: string[];
  // r8: false for a legacy bundle whose members no signature covers.
  members_signed?: boolean;
  unsigned_members?: string[];
  run_ids?: string[];
  // What a signed run statement says its capsule's seal did not cover.
  seal_notes?: string[];
  // Set when the bundle says it is a selection. Absent is not "holds every run".
  scope_note?: string | null;
}

export interface EvalHistoryResponse {
  asset_id: string;
  history: Array<{
    eval_id: string;
    suite_name: string;
    passed: boolean;
    score: number | null;
    run_at: string;
  }>;
}

export interface AssetDiffEntry {
  key: string;
  from?: unknown;
  to?: unknown;
  value?: unknown;
}

export interface AssetDiffResult {
  name: string;
  from_version: string;
  to_version: string;
  changed: Array<{ key: string; from: unknown; to: unknown }>;
  added: Array<{ key: string; value: unknown }>;
  removed: Array<{ key: string; value: unknown }>;
  identical: boolean;
}

export interface HoldRecord {
  hold_id: string;
  registry: string;
  reason: string;
  duration_days: number | null;
  created_at: string;
  released_at: string | null;
}

export interface HoldRegistry {
  name: string;
  holds: HoldRecord[];
}

/** A retention binding with `legal_hold: true`. What it matches is not listed. */
export interface BindingHold {
  hold_id: string;
  registry: string;
  binding_id: string;
}

/** A retention policy, or one of its bindings, whose hold cannot be read. */
export interface UnknownBindingHold {
  registry: string;
  binding_id: string | null;
  reason: string;
}

export interface HoldsListResult {
  total_active: number;
  registries: HoldRegistry[];
  /** Not counted in `total_active`. Absent from an older server, which is not "none". */
  binding_holds?: BindingHold[];
  /** Not empty: more may be held than `binding_holds` says. */
  binding_holds_unknown?: UnknownBindingHold[];
}

export interface LineageEdgePayload {
  edge_id: string;
  edge_type: 'consumed' | 'produced_by' | 'replayed_from' | 'evaluated_by' | 'derived_from' | 'attested_by' | 'contains' | 'delegated_to' | 'spawned';
  source: string;
  target: string;
  capsule_run_id: string;
  confidence: string;
  created_at: string;
  direction: string;
  schema_version: string;
  emitter: { name: string; version: string };
}

/** `/api/lineage/edges` page (ADR-0199 bounded paging; `total`/`truncated` are additive). */
export interface LineageEdgesPage {
  count: number;
  edges: LineageEdgePayload[];
  /** True edge count in the store; absent from older servers. */
  total?: number;
  next_cursor?: string | null;
  /** True when older edges were not returned. */
  truncated?: boolean;
}

// ---------- Policy check (DC-5) ----------

export interface PolicySubject {
  user: string;
  roles: string[];
}

export interface PolicyResource {
  kind: string;
  ref: string;
  eval_score?: number;
  unsafe_skips?: number;
  redaction_proof_present?: boolean;
}

export interface PolicyInput {
  action: string;
  subject: PolicySubject;
  resource: PolicyResource;
  context?: Record<string, unknown>;
}

export interface PolicyDecision {
  allow: boolean;
  reason: string;
  decision_id: string;
  policy_path: string;
  trace_text?: string;
}

export interface RegistrationSuggestion {
  asset_type: string;
  detected_name: string;
  detected_version: string;
  confidence: number;
  call_count: number;
  draft_spec_yaml: string;
  warnings: string[];
}

export interface SuggestionsResult {
  total_capsules_analyzed: number;
  suggestions: RegistrationSuggestion[];
}

// ---------- Tool permission events (cap-004) ----------

export interface ToolPermissionEventRecord {
  entity_type: 'tool_permission_event';
  capsule_id: string;
  event_id: string;
  tool_name: string;
  tool_id: string;
  policy_id: string;
  permission_level: 'read' | 'write' | 'execute' | 'network' | 'filesystem' | 'escalated';
  decision: 'allowed' | 'denied' | 'escalated_to_human';
  authorising_identity: string;
  human_approval_required: boolean;
  human_approval_obtained: boolean | null;
  approval_principal: string | null;
  decision_latency_ms: number;
  capsule_timestamp_utc: string;
}

// ---------- NovaSeal maker-checker (ADR-0059) ----------

export interface SealPolicyPredicate {
  proposer_key_ids?: string[];
  approver_key_ids?: string[];
  bypass_valid_duration_hours?: number;
  self_approval?: boolean;
  approval_threshold?: number;
  [key: string]: unknown;
}

export interface SealPolicyResponse {
  /** false when no promotion policy has been signed yet (200, not 404). */
  configured?: boolean;
  version: number | null;
  predicate: SealPolicyPredicate | null;
  created_at: string | null;
  detail?: string;
}

export interface SealProposalSummary {
  uuid: string;
  capsule_id: string;
  proposer_subject: string;
  justification: string;
  timestamp: string;
  policy_version: string;
  has_approval: boolean;
  approver_subject: string | null;
  approval_timestamp: string | null;
  /** Null when no approval is stored; absent from servers that predate the field. */
  decision?: 'approved' | 'rejected' | 'unreadable' | null;
}

export interface SealCheckResult {
  check: number;
  name: string;
  passed: boolean;
  message: string;
}

export interface SealVerifyResponse {
  capsule_id: string;
  passed: boolean;
  exit_code: number;
  message: string;
  /** An active bypass decided `passed`; the checks did not run. */
  bypass_used?: boolean;
  /** On a pass, the environment that was signed for; the verifier does not check it. */
  target_environment?: string | null;
  check_results: SealCheckResult[];
}

export interface SealBypassRequest {
  reason: string;
  duration_hours: number;
  key_pem: string;
  cert_pem: string;
  target_env: string;
}

export interface SealBypassResponse {
  bypass_uuid: string;
  capsule_id: string;
  authorized_by: string;
  valid_until: string;
  target_env: string;
}

// ---------- Admin: token + role management (DD-8) ----------

/** One row of the erasure queue. In the state `UNKNOWN` the row cannot be read, and null is "not known". */
export interface ErasureRequestRow {
  request_id: string | null;
  subject_sha256: string | null;
  state: string;
  reason: string | null;
  requested_at: string | null;
  executed_at: string | null;
  capsule_ids: string[] | null;
  /** Names the subject: not for display. */
  receipt: Record<string, unknown> | null;
  receipt_sha256: string | null;
  error_class: string | null;
  error_detail: string | null;
}

export interface ErasureStatus {
  cap003_enabled: boolean;
  crypto_shred_available?: boolean;
  requests: ErasureRequestRow[];
  /** How many rows cannot be read, also those that are not in `requests`. Absent on an older server. */
  unreadable?: number;
  not_erased?: string[];
}

export interface TokenRecord {
  label: string;
  fingerprint: string;
  created_at: string;
  revoked: boolean;
}

export interface TokensListResult {
  tokens: TokenRecord[];
  session_token_fingerprint: string;
  /** True when older tokens are left out. */
  truncated?: boolean;
}

export interface IssueTokenResult {
  ok: boolean;
  token: string;
  fingerprint: string;
  label: string;
  warning: string;
}

export interface RevokeTokenResult {
  ok: boolean;
  fingerprint: string;
  revoked: boolean;
}

export interface RolesListResult {
  server_mode: boolean;
  roles: unknown[];
  message: string;
  /** True when there are more assignments than `roles` holds. */
  truncated?: boolean;
}

// ---------- B-1: cursor-based run search ----------

/** With no runs index the server reads a bounded number of capsules; this says what it left out. */
export interface RunListTruncation {
  read: number;
  on_disk: number;
  reason: string;
  remedy: string;
}

export interface RunSearchPage {
  items: RunSummary[];
  next_cursor: string | null;
  total_approx: number;
  /** Present only when capsules were left unread: the items and `total_approx` are partial. */
  truncation?: RunListTruncation;
}

/** One place where the searched text is in a run (`GET /api/runs/search?scope=content`). */
export interface ContentMatch {
  stream: string;
  ref: string;
  line_no: number | null;
  /** A piece of the stored text; the matched words stand between `snippet_markers`. Text, never HTML. */
  snippet: string;
}

export interface ContentSearchItem {
  run_id: string;
  created_at: string | null;
  status: string | null;
  matches: ContentMatch[];
  /** The run has more matches than `matches` holds. */
  matches_truncated: boolean;
  /** Present and true when the run's seal does not verify. */
  seal_invalid?: boolean;
}

/** The answer of a content search (experimental, ADR-0204). It has no cursor. */
export interface ContentSearchPage {
  items: ContentSearchItem[];
  next_cursor: null;
  total_approx: number;
  /** More runs matched than `limit`. */
  truncated: boolean;
  snippet_markers?: string[];
  /** A run within the filters is only partly in the index: no match does not mean absent. */
  incomplete: boolean;
  partly_indexed: { total: number; run_ids: string[] };
}

// ---------- B-4: stats with approximate flag ----------

export interface StatsResult {
  /** Run counts are `null` when `aggregate` refuses (a partial runs index). */
  run_count: number | null;
  failed_run_count: number | null;
  passed_run_count: number | null;
  /**
   * #273: runs whose capsule still carries `metadata.capture_incomplete` (also counted
   * above by recorded status). Absent on older servers; `null` until a large store has
   * been checked in full. Either way the count is unknown, never zero.
   */
  incomplete_run_count?: number | null;
  aggregate?: AggregateVerdict;
  asset_count: number;
  pending_eval_count: number;
  production_asset_count: number;
  approximate?: boolean;
  cached_at?: string | null;
}

// ---------- Capsule verify result (v0.26.5) ----------

/** One entry of unseal-record.json. The file is unsigned: it explains, it proves nothing. */
export interface UnsealEvent {
  unsealed_at: string;
  unsealed_by: string;
  reason: string;
  command: string;
  seal_moved_to: string;
}

export interface CapsuleVerifyResult {
  sealed: boolean;
  // Set when the seal was removed on purpose (`nova redact --force-unseal`); never verified.
  unsealed?: boolean;
  /** The seal was removed and the log says it existed. */
  tampered?: boolean;
  /** A removed seal that unseal-record.json does not explain. */
  inconsistent?: boolean;
  /** Why `sealed_manifest_digest` is or is not there, as `nova verify --json` names it. */
  sealed_manifest_digest_status?: string;
  /** The log holds this run's seal and no record explains why it is gone. */
  seal_logged_and_gone?: boolean;
  /** No seal, and unseal-record.json cannot be used: not known to be never sealed. */
  unseal_record_unusable?: boolean;
  unseal?: UnsealEvent | null;
  kept_seals?: string[];
  configured: boolean | null;
  capsule_id?: string;
  signature_ok?: boolean;
  // null when the capsule carries no RFC 3161 token (ADR-0301): absent, not passed.
  timestamp_ok?: boolean | null;
  // ADR-0297 Am.2: timestamp_ok is token integrity; only 'anchored' is trusted time.
  timestamp_trust?: 'anchored' | 'unanchored' | 'absent' | 'invalid';
  log_integrity_ok?: boolean;
  log_inclusion?: string;
  sealer_log?: string;
  unanchored_claims?: string[];
  valid?: boolean;
  errors?: string[];
  message?: string;
  // Per-check fields (issue #271). Names follow `nova verify --json` where it has
  // one. Absent (older server, config error) means "not reported", never "passed".
  timestamp_gen_time?: string | null;
  tsa_subject?: string | null;
  capsule_binding_ok?: boolean;
  identity_trust?: 'none' | 'self-asserted' | 'local-ca-pinned' | 'ca-anchored';
  identity_statement?: string | null;
  signer_subject?: string | null;
  local_seal_identity?: boolean;
  pae_encoding?: string | null;
  signing_intent?: string | null;
  signing_intent_status?: 'signed' | 'label-only' | 'mismatch' | 'absent';
  timestamp_present?: boolean;
  timestamp_strict?: boolean;
  log_notes?: string[];
  capsule_id_ok?: boolean;
  manifest_file?: string;
  manifest_present?: boolean;
  manifest_ok?: boolean;
  unsealed_manifests?: string[];
  unsealed_refs?: string[];
  evidence_digests_present?: boolean;
  evidence_digests_ok?: boolean;
  binding_errors?: string[];
  ca_chain_checked?: boolean;
  ca_chain_ok?: boolean | null;
  ca_chain_reason?: string | null;
  tsa_chain_checked?: boolean;
  tsa_chain_ok?: boolean | null;
  tsa_chain_reason?: string | null;
  capture_tampered?: string | null;
  special_entries?: string[];
  /** Files the seal does not cover; null when that was not checked. */
  not_covered_by_seal?: string[] | null;
  // Counts and one digest, never content (issue #271).
  redaction_proof?: {
    present: boolean;
    usable: boolean;
    sha256: string | null;
    findings_total: number | null;
    unsafe_skips: number | null;
  };
  recorded_inputs?: { input_files: number; asset_records: number | null };
  /** Why the capture did not finish; null when it did. */
  capture_incomplete?: string | null;
  /** Stream lines that are not JSON objects; null when a stream could not be checked. */
  unreadable_lines?: number | null;
}

// ---------- OpenLineage export result (v0.26.5) ----------

export interface OpenLineageExportResult {
  ok: boolean;
  run_id: string;
  event_count: number;
  events: unknown[];
  /** Lines of lineage.jsonl that could not be read and are not in the events. */
  skipped_lines?: number;
  error?: string;
  seal_status?: string;
  seal_reason?: string;
}

// ---------- B-3: SSE stream helper ----------

/**
 * A single-use ticket for one connection to the run stream. `EventSource` cannot
 * send a header, so the URL carries the ticket and the token stays out of it.
 */
export async function mintRunStreamTicket(signal?: AbortSignal): Promise<string> {
  const body = await postJson<{ ticket: string }>('/api/stream-ticket', { stream: 'runs' }, signal);
  return body.ticket;
}

/** A short-lived, read-only token for a topology viewer on another origin. */
export interface TopologyCredential {
  token: string;
  scope: 'read';
  /** When it stops working (ISO 8601). */
  expires_at: string;
  expires_in: number;
}

/**
 * Ask the server for the credential a topology viewer on another origin receives in
 * place of this dashboard's own token. Needs the server token or an admin token.
 */
export async function mintTopologyCredential(signal?: AbortSignal): Promise<TopologyCredential> {
  return postJson<TopologyCredential>('/api/topology/credential', {}, signal);
}

export interface RunStreamHandle {
  /** Stop the stream and cancel any pending reconnect. */
  close(): void;
}

/** Connection detail passed as the second argument of `onStatus`. */
export interface RunStreamStatus {
  connected: boolean;
  /**
   * True on an open that follows a failure. The stream has no event IDs and no
   * replay, so runs created during the gap were never delivered: the caller
   * must reload its list before calling it current again.
   */
  reconnected: boolean;
  /** Consecutive failed attempts so far (0 while healthy). */
  attempt: number;
  /** Delay before the next attempt in ms; null while connected or waiting for the tab. */
  retryInMs: number | null;
  /**
   * The tab is hidden; the next attempt waits until it is visible again
   * (a background tab does not keep retrying a dead server). Optional: absent
   * means false.
   */
  waitingForVisible?: boolean;
  /**
   * The server's reason when the last handshake was refused (HTTP 403): the
   * token may no longer read the run list, so the caller must drop the runs it
   * shows and show this instead. Cleared only by an open: while a refusal is
   * known, later failed handshakes are not asked about again (each probe the
   * server refuses is one more audited denial). Optional: absent means not refused.
   */
  refused?: string | null;
  /**
   * The server has no stream-ticket route (HTTP 404 or 405), so it is older
   * than this console and sends it no live updates. Retrying goes on, and a
   * ticket or an open clears it. Optional: absent means false.
   */
  unsupported?: boolean;
}

/** What the run list shows while `unsupported`. */
export const LIVE_UPDATES_UNSUPPORTED = 'Live updates need server >= 0.114.0';

/** How long the refusal probe of a failed handshake may take (ms). */
export const RUN_STREAM_PROBE_TIMEOUT_MS = 10_000;

/**
 * Why did the stream's handshake fail? `EventSource` reports every failure as a
 * bare `error` event, with no HTTP status. So after a handshake that never
 * opened, the same URL is asked once with `fetch` (token in the header, never
 * the URL), which does see the status: a 403 resolves to the server's reason,
 * anything else (an open stream, a 5xx, no answer) resolves to null. A 401
 * ends the session exactly as every other request does (the connection is
 * cleared and the app returns to the connect screen) and resolves to null.
 * A stream that does open is cancelled at once; the probe never reads events.
 * `signal` cancels the probe (the stream was closed or a newer handshake began).
 * Never rejects.
 */
export async function probeRunStreamRefusal(
  timeoutMs: number = RUN_STREAM_PROBE_TIMEOUT_MS,
  signal?: AbortSignal,
): Promise<string | null> {
  const { token, base } = getCfg();
  if (!token || typeof fetch !== 'function' || signal?.aborted) return null;
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), timeoutMs);
  const cancel = () => abort.abort();
  signal?.addEventListener('abort', cancel);
  try {
    const res = await sendRequest(`${base}/api/runs/stream`, withBearer(token, { signal: abort.signal }));
    if (res.status === 401) {
      await refused401(token, base);
      return null;
    }
    if (res.status !== 403) return null;
    let message = `${res.status} ${res.statusText}`.trim();
    try {
      message = bodyMessage(await res.json(), message);
    } catch {
      /* keep the status line */
    }
    return message;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', cancel);
    abort.abort(); // an open stream is closed, not read
  }
}

/**
 * Managed SSE stream with capped, jittered exponential-backoff reconnect.
 *
 * Any error closes the EventSource and the wrapper schedules the next attempt
 * itself, instead of leaving it to the browser's fixed-interval auto-retry (a
 * dead server would otherwise be retried every few seconds forever). Delays
 * grow 1s → 30s with "equal jitter" (each delay is drawn from [d/2, d]) so many
 * tabs do not reconnect in lockstep; the attempt counter resets only after a
 * connection has stayed up for `stableMs` or delivered an event, so a server
 * that accepts and immediately drops cannot cause a tight reconnect loop. While
 * the tab is hidden no attempt is made until it is visible again (an open
 * connection is left open while hidden; only retries wait).
 * `onStatus` reports live connection state so the UI can show "reconnecting…".
 */
/** Tunables for the exponential-backoff reconnect loop (exported for tests). */
export const RUN_STREAM_BACKOFF = {
  /** First reconnect delay, in ms. */
  baseMs: 1000,
  /** Hard cap on the reconnect delay, in ms. */
  maxMs: 30000,
  /** Multiplier applied per consecutive failure. */
  factor: 2,
  /** A connection open at least this long (ms) counts as healthy and resets the backoff. */
  stableMs: 10000,
} as const;

/**
 * How long an open run stream may stay silent before it is treated as dropped.
 * The server sends a `heartbeat` event every 15 s while it has no run to send, so
 * this is three missed beats. It applies only to a connection that has already
 * delivered a heartbeat: a server that sends none (an older one) is never judged
 * by silence, because for it silence is normal.
 */
export const RUN_STREAM_SILENCE_MS = 45_000;

/**
 * Pure backoff calculator. Given the number of consecutive failed attempts
 * (1 = first retry), returns the delay before the next attempt, capped at
 * `maxMs`. Deterministic and side-effect free so it can be unit-tested without
 * a live EventSource.
 */
export function nextBackoffDelay(
  attempt: number,
  opts: { baseMs?: number; maxMs?: number; factor?: number } = {},
): number {
  const baseMs = opts.baseMs ?? RUN_STREAM_BACKOFF.baseMs;
  const maxMs = opts.maxMs ?? RUN_STREAM_BACKOFF.maxMs;
  const factor = opts.factor ?? RUN_STREAM_BACKOFF.factor;
  const n = Math.max(1, Math.floor(attempt));
  const delay = baseMs * Math.pow(factor, n - 1);
  return Math.min(delay, maxMs);
}

/**
 * `nextBackoffDelay` with equal jitter: a delay in [d/2, d], never above the
 * cap and never below half the base. `random` is injectable for tests.
 */
export function jitteredBackoffDelay(
  attempt: number,
  random: () => number = Math.random,
  opts: { baseMs?: number; maxMs?: number; factor?: number } = {},
): number {
  const d = nextBackoffDelay(attempt, opts);
  const r = Math.min(1, Math.max(0, Number(random()) || 0));
  return Math.round(d / 2 + r * (d / 2));
}

export function openManagedRunStream(
  onRun: (run: RunSummary) => void,
  onStatus?: (connected: boolean, status: RunStreamStatus) => void,
  opts: {
    random?: () => number;
    /** Why a handshake failed: the server's reason on a 403, else null (tests inject one). */
    probe?: (signal: AbortSignal) => Promise<string | null>;
    /** The ticket for the next connection; a plain string connects at once (tests). */
    ticket?: (signal: AbortSignal) => string | Promise<string>;
  } = {},
): RunStreamHandle {
  const { base } = getCfg();
  const requestTicket = opts.ticket ?? mintRunStreamTicket;
  /** The ticket request in flight, aborted by close(). */
  let minting: AbortController | null = null;
  const random = opts.random ?? Math.random;
  const probe = opts.probe ?? ((signal: AbortSignal) => probeRunStreamRefusal(RUN_STREAM_PROBE_TIMEOUT_MS, signal));
  let es: EventSource | null = null;
  let closed = false;
  let attempt = 0;
  let hadFailure = false;
  let openedAt: number | null = null;
  let waitingForVisible = false;
  let timer: ReturnType<typeof setTimeout> | null = null;
  /** Fires when the open stream has been silent for RUN_STREAM_SILENCE_MS (see there). */
  let silence: ReturnType<typeof setTimeout> | null = null;
  const stopSilenceWatch = (): void => {
    if (silence) { clearTimeout(silence); silence = null; }
  };
  /** The reason the last handshake was refused (HTTP 403); null otherwise. */
  let refused: string | null = null;
  /** True while the server has no ticket route. */
  let unsupported = false;
  /** The last reported state, so a late probe result can be re-reported as is. */
  let lastConnected = false;
  let lastRetryInMs: number | null = null;
  /** Counts handshakes; a probe answers only for the handshake that started it. */
  let handshake = 0;
  /** The probe in flight, aborted by close() and by the next handshake. */
  let probing: AbortController | null = null;
  const stopProbe = (): void => {
    probing?.abort();
    probing = null;
  };

  const pageHidden = (): boolean =>
    typeof document !== 'undefined' && document.hidden === true;

  const report = (connected: boolean, retryInMs: number | null, reconnected = false): void => {
    lastConnected = connected;
    lastRetryInMs = retryInMs;
    onStatus?.(connected, {
      connected, reconnected, attempt, retryInMs, waitingForVisible, refused,
      unsupported,
    });
  };

  /**
   * Ask why a handshake failed. Retrying is not held up by it (the backoff is
   * already scheduled). Only a 403 is reported, and only while no newer
   * handshake has started; a newer handshake or close() aborts the probe.
   */
  const explainFailedHandshake = (id: number): void => {
    stopProbe();
    const ctl = new AbortController();
    probing = ctl;
    void probe(ctl.signal).then(
      (reason) => {
        if (probing === ctl) probing = null;
        if (ctl.signal.aborted || closed || id !== handshake || es !== null) return;
        if (!reason || reason === refused) return;
        refused = reason;
        report(lastConnected, lastRetryInMs);
      },
      () => { if (probing === ctl) probing = null; /* a probe that throws explains nothing */ },
    );
  };

  /** True (and reported) when the attempt must wait for the tab to become visible. */
  const deferWhileHidden = (): boolean => {
    if (!pageHidden()) return false;
    waitingForVisible = true;
    report(false, null);
    return true;
  };

  const scheduleRetry = (): void => {
    if (closed) return;
    if (deferWhileHidden()) return;
    const delay = jitteredBackoffDelay(attempt, random);
    timer = setTimeout(connect, delay);
    report(false, delay);
  };

  function connect(): void {
    timer = null;
    if (closed) return;
    // The first connection opens even in a background tab; only retries wait.
    if (hadFailure && deferWhileHidden()) return;
    waitingForVisible = false;
    stopProbe(); // a newer handshake: the last one's probe no longer matters
    const id = ++handshake;
    const ctl = new AbortController();
    const got = requestTicket(ctl.signal); // single use: one per connection
    if (typeof got === 'string') {
      openSource(id, got);
      return;
    }
    minting = ctl;
    const deadline = setTimeout(() => ctl.abort(), RUN_STREAM_PROBE_TIMEOUT_MS);
    const settle = (): boolean => {
      clearTimeout(deadline);
      if (minting !== ctl) return false;
      minting = null;
      return !closed && id === handshake;
    };
    void got.then(
      (value) => { if (settle()) openSource(id, value); },
      (err: unknown) => {
        if (!settle()) return;
        hadFailure = true;
        attempt += 1;
        if (err instanceof ServeApiError) {
          if (err.status === 403) refused = err.message;
          if (err.status === 404 || err.status === 405) unsupported = true;
        }
        scheduleRetry();
      },
    );
  }

  function openSource(id: number, ticket: string): void {
    unsupported = false;
    const current = new EventSource(`${base}/api/runs/stream?ticket=${encodeURIComponent(ticket)}`);
    es = current;
    /** True once this connection has delivered a heartbeat: only then is silence a fault. */
    let beating = false;
    const watchSilence = (): void => {
      stopSilenceWatch();
      silence = setTimeout(() => drop(), RUN_STREAM_SILENCE_MS);
    };
    current.onopen = () => {
      if (closed || es !== current) return;
      openedAt = Date.now();
      const reconnected = hadFailure;
      hadFailure = false;
      refused = null;
      report(true, null, reconnected);
    };
    current.onmessage = (ev) => {
      if (closed || es !== current) return;
      attempt = 0; // the server is delivering: healthy
      if (beating) watchSilence();
      try { onRun(JSON.parse(ev.data) as RunSummary); } catch { /* ignore malformed event */ }
    };
    // Named events are not seen by onmessage. Absent in minimal test doubles only.
    if (typeof current.addEventListener === 'function') {
      current.addEventListener('heartbeat', () => {
        if (closed || es !== current) return;
        beating = true;
        watchSilence();
      });
    }
    // An error, or a silence the heartbeat promised would not happen: the stream is
    // dropped and the next open is a reconnect, which reloads the list.
    const drop = (): void => {
      if (closed || es !== current) return;
      stopSilenceWatch();
      // A handshake that never opened may have been refused. After a drop of an
      // open stream (the server ends it when the token is revoked), the next
      // ticket request says why.
      const neverOpened = openedAt === null;
      if (openedAt !== null && Date.now() - openedAt >= RUN_STREAM_BACKOFF.stableMs) attempt = 0;
      openedAt = null;
      current.close();
      es = null;
      hadFailure = true;
      attempt += 1;
      scheduleRetry();
      // Ask once per refusal episode: while a refusal is known (until an open
      // clears it), a failed handshake is not probed again.
      if (neverOpened && refused === null) explainFailedHandshake(id);
    };
    current.onerror = drop;
  }

  // A network that returns (a server on another host) brings a pending retry
  // forward. Nothing waits for it: `navigator.onLine` is false on a machine with
  // only loopback, where the server is perfectly reachable.
  const onOnline = (): void => {
    if (closed || !timer) return;
    clearTimeout(timer);
    // Jitter, so tabs that come back online together do not stampede.
    const delay = jitteredBackoffDelay(1, random);
    timer = setTimeout(connect, delay);
    report(false, delay);
  };
  if (typeof window !== 'undefined') window.addEventListener('online', onOnline);

  const onVisibility = (): void => {
    if (closed || !waitingForVisible || pageHidden() || es || timer || minting) return;
    waitingForVisible = false;
    // Jittered: tabs revealed together must not stampede.
    const delay = jitteredBackoffDelay(1, random);
    timer = setTimeout(connect, delay);
    report(false, delay);
  };
  if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVisibility);

  connect();

  return {
    close(): void {
      closed = true;
      minting?.abort();
      minting = null;
      if (typeof window !== 'undefined') window.removeEventListener('online', onOnline);
      if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVisibility);
      if (timer) { clearTimeout(timer); timer = null; }
      stopSilenceWatch();
      stopProbe();
      if (es) { es.close(); es = null; }
    },
  };
}

export interface IncidentDeadline {
  obligation: string;
  basis: string;
  anchor: string;
  deadline: string;
  days_remaining: number;
  overdue: boolean;
}

export interface IncidentTransition {
  kind: 'status' | 'attestation' | (string & {});
  from_value: string | null;
  to_value: string;
  at: string;
  /** Token fingerprint or `cli`; absent on older entries. */
  actor?: string | null;
}

export interface IncidentView {
  id: string;
  title: string;
  classification: string;
  severity: string;
  status: string;
  occurred_at: string;
  aware_at: string | null;
  run_ids: string[];
  /** When the record was opened in NovaFabric (server field; optional for older servers). */
  created_at?: string;
  /** Forward-only status / attestation transitions, oldest first. */
  history?: IncidentTransition[];
  attestation_ref?: string | null;
  deadlines: IncidentDeadline[];
  nearest_deadline?: string;
  nearest_obligation?: string;
  hours_remaining?: number;
  overdue?: boolean;
}

/** Whether this credential may open an incident (`open_access` on `GET /api/incidents`; absent on older servers). */
export interface IncidentOpenAccess {
  required_scope: string | null;
  held_scope: string | null;
  permitted: boolean;
}

// ---------- Accountability Spine response shapes (ADR-0093/0094/0095) ----------
export type EnergyConfidence = 'measured' | 'apportioned' | 'declared' | 'unknown';

export interface EnergyReceipt {
  action_ref: { kind: string; id: string };
  measured_joules: number | null;
  measurement_source: string;
  confidence: EnergyConfidence;
  carbon_g_co2e: number | null;
}

export interface EnergyConservation {
  status: string;
  attributed_joules_sum: number;
  node_measured_joules: number | null;
  divergence_pct: number | null;
  receipts_total: number;
  receipts_measured: number;
  receipts_declared: number;
  receipts_unavailable: number;
}

export interface EnergyResponse {
  receipts: EnergyReceipt[];
  conservation: EnergyConservation | null;
}

export interface LedgerResponse {
  ok: boolean;
  status: string;
  exit_code: number;
  reasons: string[];
  stream_verdicts: Record<string, string>;
}

// P5 — forensics timeline (GET /api/runs/{run_id}/forensics-timeline).
// Deterministic reconstruction from the run's own sealed capsule via the same
// forensics.timeline.merge_timeline core `nova forensics timeline` uses.
export interface ForensicsTimelineEvent {
  ts: string; // sealed ISO-8601 timestamp (verbatim, never the system clock)
  source_capsule: string;
  seq: number;
  kind: string; // "run" | "model-call" | "tool-call" | ...
  detail: string | null;
}
export interface ForensicsTimeline {
  incident_id: string;
  events: ForensicsTimelineEvent[];
  gaps: string[]; // evidence that could not be reconstructed (deduped, sorted)
  honesty_line: string;
  // null (or absent, from an older server) = no cited capsule's seal was checked.
  source_checks?: ForensicsSourceCheck[] | null;
}
export interface ForensicsSourceCheck {
  capsule: string;
  status: 'verified' | 'failed' | 'unsealed' | 'missing' | 'unsafe-name' | 'not-checked';
  detail: string | null;
}

// Replay workspace (issue #269): GET /api/runs/{run_id}/replayability, read-only.
// `current` is what a strict mocked replay would do, classified now by the server
// with the same predicates `nova replay` uses; `recorded` is the capsule's own
// replayability.json (the capturing version's prediction; absent on older capsules).
export interface ReplayabilityReason {
  code: string;
  count: number;
  refuses_strict: boolean;
  summary: string;
  detail: string;
  [extra: string]: unknown;
}
export interface ReplayabilitySummary {
  schema: string;
  classifier_version: string;
  replayable: 'full' | 'partial' | 'none';
  strict_mocked: 'start' | 'refuse';
  refusal: ({ type?: string; message?: string; guard?: string | null } & Record<string, unknown>) | null;
  reexecution: { reexecutable: boolean; source: string | null; guard: string | null };
  model_calls: Record<string, number>;
  tool_calls: Record<string, number>;
  reasons: ReplayabilityReason[];
  /** Only ever `true`: the call streams are empty and were read completely. Absent = not established. */
  nothing_recorded?: true;
}
export interface ReplayabilityView {
  run_id: string;
  current: ReplayabilitySummary | null;
  current_error: string | null;
  recorded: ReplayabilitySummary | null;
  recorded_state: 'present' | 'absent' | 'invalid';
  recorded_error: string | null;
  /** Set when a member is over the server's read bound: nothing was classified. */
  current_over_limit?: { member: string; size_bytes: number; max_bytes: number } | null;
  /** Modes the dashboard may start; none of them re-runs the workload. */
  dashboard_modes: Record<string, boolean>;
  /** Per startable mode: the scope its route requires and whether this credential holds it. */
  mode_access?: Record<string, { required_scope: string | null; held_scope: string | null; permitted: boolean }>;
  /** Replay results already written for this run, newest first (absent on older servers). */
  recorded_replays?: RecordedReplay[];
  recorded_replays_not_listed?: number;
  /** Directories past the server's scan bound, never examined: older replays may exist. */
  recorded_replays_dirs_not_scanned?: number;
  recorded_replays_error?: string | null;
}
/** One call of a recorded mocked replay, from its replay capsule (names only, never content). */
export interface ReplayCallProvenance {
  stream: 'model' | 'tool';
  provenance: 'served' | 'live' | 'refused' | 'unmatched' | 'unknown';
  placeholder: string | null;
  call_id: string | null;
  name: string | null;
  provider: string | null;
  surface: string | null;
  mutation_class: string | null;
}
/** A fidelity check exactly as `replay_result.yaml` records it (`equal: null` = not compared). */
export interface ReplayFidelityCheck {
  name: string;
  equal: boolean | null;
  advisory?: boolean;
  note?: string;
  /** `file_effects`: recorded file effects that were not compared. */
  uncompared_files?: number;
  /** `file_effects`: matched, no_file_effects, differs or not_observed. */
  finding?: string;
  /** `file_effects`: written paths not compared, each with the observed rule. */
  excluded?: { path: string; rule: string; to?: string }[];
  [extra: string]: unknown;
}
export interface ReplayFidelity {
  verdict: string;
  normalization?: string;
  checks?: ReplayFidelityCheck[];
  unchecked?: string[];
  reason?: string;
  [extra: string]: unknown;
}
/** Whether `GET /api/diff` can compare a recorded replay with its run, and why not. */
export interface ReplayComparison {
  /** `no_capsule`: nothing to compare. `not_openable`: `nova diff` with the path still works. */
  state: 'available' | 'not_openable' | 'no_capsule';
  reason: string | null;
}

export interface RecordedReplay {
  replay_id: string;
  replay_dir: string;
  mode: string | null;
  status: string | null;
  start_time: string | null;
  end_time: string | null;
  exit_code: number | null;
  divergence_reason: string | null;
  /** The recorded verdict block, verbatim; null when the result has none. */
  fidelity: ReplayFidelity | null;
  /** `complete`, `partial` or `none`, as recorded; absent from an older server. */
  network_observation_coverage?: string | null;
  network_observation_gaps?: string[];
  counts: Record<string, number | null>;
  calls: ReplayCallProvenance[];
  calls_state: 'present' | 'absent' | 'invalid' | 'over_limit';
  calls_not_listed: number;
  calls_error: string | null;
  /** Absent from an older server, which does not say whether it can open the comparison. */
  comparison?: ReplayComparison | null;
}

// Trust surfaces (ADR-0173 radar / ADR-0174 redaction x-ray), read-only.
// A guarantee the capsule cannot evidence is reported "na", never "fail" —
// an unsealed capsule is unverified, not failed.
export type RadarAxisState = 'ok' | 'warn' | 'fail' | 'na';
export type RadarVerdict = 'attested' | 'partial' | 'critical' | 'unsealed';
export interface RadarAxis {
  key: string;
  label: string;
  value: number | null; // 0..1, null when not applicable
  state: RadarAxisState;
}
export interface TrustRadar {
  capsule_id: string | null;
  axes: RadarAxis[];
  verdict: RadarVerdict;
  /** Files the seal does not cover: no axis speaks for them. */
  not_covered_by_seal?: string[];
  seal_coverage?: string | null;
}

// ADR-0174 §1 invariant: paths and states only — a field VALUE is never returned.
export type FieldState =
  | 'clear'
  | 'redacted'
  | 'secret_scrubbed'
  | 'never_captured'
  | 'unknown';
export interface FieldXRay {
  path: string;
  state: FieldState;
}
export interface XRayReport {
  capsule_id: string | null;
  fields: FieldXRay[];
  counts: Record<string, number>;
  sensitive_total: number;
  sensitive_protected: number;
  coverage: number | null;
}

// P6 — cost-analytics trio (POST compute endpoints wrapping the nova cost cores).
export interface SpendAttribution {
  total_spend: number;
  productive_spend: number;
  wasted_spend: number;
  wasted_fraction: number;
  productive_statuses: string[];
  by_status: Record<string, number>;
}
export interface FairnessMetric {
  dimension: string;
  shares: Record<string, number>;
  gini: number;
  max_mean_ratio: number;
}
export interface FairnessReport {
  metrics: FairnessMetric[];
}
export interface UsageBreakdown {
  /** null, like the flags below, when no usage category was reported: unknown, not zero. */
  counted_tokens: number | null;
  composition: Record<string, number>;
  cached_read_ratio: number | null;
  has_reasoning_tokens: boolean | null;
  is_multimodal: boolean | null;
  extra_total: number | null;
}

export type SafetyBackingState = 'SUPPORTED' | 'UNSUPPORTED' | 'CONTESTED' | 'UNKNOWN';

export interface SafetyCaseNode {
  node_type: string;
  id: string;
  statement?: string;
  backing_state?: SafetyBackingState;
  contest_reason?: string | null;
  [key: string]: unknown;
}

export interface SafetyCaseResponse {
  template_id: string;
  top_claim_id: string;
  nodes: SafetyCaseNode[];
  residual_risk: unknown;
  case_hash: string;
}

export interface CaptureLevelInfo {
  current_level: string;
  env_var: string;
  tiers: Record<string, string[]>;
  allowlist_enforced?: boolean;
  enforcement?: Record<string, { enforced: boolean; effect: string }>;
  note: string;
}

/** How `/api/cost/report` qualifies its totals (ADR-0234). */
export interface CostAggregate {
  computable: boolean;
  condition?: string;
  reason?: string;
  remedy?: string;
  notes?: {
    cost_is_lower_bound?: boolean;
    /** Runs whose model calls could not be read, so they may be left out. */
    unreadable_runs?: number;
    /** False: the server could not count such runs. */
    unreadable_runs_checked?: boolean;
  };
}

export const api = {
  /**
   * One read operation of the console (experimental): `POST /api/console/read/<slug>`.
   * A server started without `--console-read` has no such route and answers 404.
   */
  // The server gives a read 10 s, so silence past the shared deadline is a server that will
  // not answer. The caller's cancel still ends the request at once.
  consoleRead: (slug: string, params: Record<string, unknown>, signal?: AbortSignal) =>
    withDeadline((deadline) => {
      const either = new AbortController();
      for (const from of [signal, deadline]) {
        if (from?.aborted) either.abort(from.reason);
        from?.addEventListener('abort', () => either.abort(from.reason), { once: true });
      }
      return postJson<{ operation: string; result: unknown; truncated: boolean; warnings: string[] }>(
        `/api/console/read/${encodeURIComponent(slug)}`, params, either.signal,
      );
    }),

  listRuns: (q: { limit?: number; offset?: number; since?: string; until?: string; status?: string; q?: string } = {}) =>
    request<{ count: number; total: number; has_more: boolean; limit: number; offset: number; capsule_dir: string; runs: RunSummary[] }>('/api/runs', q as Record<string, unknown>)
      .then(r => (Array.isArray(r.runs) ? { ...r, runs: r.runs.map(drawableRun) } : r)),

  // B-1: cursor-based search
  searchRuns: (q: { cursor?: string | null; limit?: number; q?: string; status?: string; since?: string; until?: string } = {}) => {
    const params: Record<string, unknown> = { limit: q.limit ?? 50 };
    if (q.cursor) params.cursor = q.cursor;
    if (q.q) params.q = q.q;
    if (q.status) params.status = q.status;
    if (q.since) params.since = q.since;
    if (q.until) params.until = q.until;
    return request<RunSearchPage>('/api/runs/search', params)
      .then(r => (Array.isArray(r.items) ? { ...r, items: r.items.map(drawableRun) } : r));
  },

  /** `nova search <text>`: the stored text of runs, by relevance. Experimental (ADR-0204). */
  searchRunContent: (
    q: { q: string; limit?: number; status?: string; since?: string; until?: string },
    signal?: AbortSignal,
  ) => request<ContentSearchPage>('/api/runs/search', { scope: 'content', ...q }, signal),

  /** A run and its records, or one page of each record list. */
  getRun: (run_id: string, page?: { limit: number; offset?: number }) =>
    request<FullCapsule>(`/api/runs/${encodeURIComponent(run_id)}`, { ...page }),
  /** The run record with a one-line record page: the manifest is whole, however long the run. */
  getRunManifest: (run_id: string) =>
    request<FullCapsule & { findings?: Array<{ code: string; message: string }> }>(
      `/api/runs/${encodeURIComponent(run_id)}`, { limit: 1 },
    ),
  // nova score submit (needs the operate scope)
  submitScore: (run_id: string, body: ScoreSubmission) =>
    postJson<{ score: { score_id: string }; idempotent_replay: boolean; config_bound: boolean }>(
      `/api/runs/${encodeURIComponent(run_id)}/scores`, body,
    ),

  // Filter bar (ADR-0232 D1/D3, ADR-0233) — same predicates as `nova query --where`.
  parseFilter: (f: string) => request<FilterParseResult>('/api/filter/parse', { f }),
  filterRuns: (
    q: { f: string; scope?: string; since?: string; until?: string; limit?: number },
    signal?: AbortSignal,
  ) => {
    const params: Record<string, unknown> = { f: q.f };
    if (q.scope && q.scope !== 'node') params.scope = q.scope;
    if (q.since) params.since = q.since;
    if (q.until) params.until = q.until;
    if (q.limit) params.limit = q.limit;
    return request<unknown>('/api/filter/runs', params, signal)
      // A body that is not JSON is an unreadable answer, not an unreachable server.
      .catch((e: unknown) => { if (e instanceof SyntaxError) return null; throw e; })
      .then((body) => {
        const read = readFilterRuns(body);
        if (read) return read;
        throw new ServeApiError(200, 'the server\'s answer to this filter could not be read. Check that the dashboard and the server are the same version.');
      });
  },
  suggestFilterValues: (dimension: string) =>
    request<FilterSuggestResult>('/api/filter/suggest', { dimension }),

  // Analytics summary — pre-aggregated day buckets from the runs index.
  analyticsSummary: (
    q: { since?: string; until?: string; f?: string; status?: string; q?: string } = {},
  ) => {
    const params: Record<string, unknown> = {};
    if (q.since) params.since = q.since;
    if (q.until) params.until = q.until;
    // The caller's view state, so the server can refuse an aggregate that
    // would describe a different population than the caller's table.
    if (q.f) params.f = q.f;
    if (q.status && q.status !== 'all') params.status = q.status;
    if (q.q) params.q = q.q;
    return request<AnalyticsSummary>('/api/analytics/summary', params);
  },
  // P4 — custom query panel: POST /api/query, {q, engine?} where q is a
  // Capsule Query DSL JSON/YAML document (same shape as `nova query --query-file`).
  runQuery: (q: string, engine?: string) =>
    postJson<QueryPanelResult>('/api/query', engine ? { q, engine } : { q }),

  // ADR-0232 D4 saved views (nova view files).
  listSavedViews: () =>
    request<{ views_dir: string; views: ServerSavedView[]; warnings: string[]; truncated?: boolean }>('/api/views'),
  saveView: (name: string, state: RunsViewState, overwrite = false) =>
    postJson<{ ok: boolean; path: string; view: ServerSavedView }>('/api/views', { name, ...state, overwrite }),
  deleteView: (viewId: string) =>
    deleteRequest<{ ok: boolean; deleted: string }>(`/api/views/${encodeURIComponent(viewId)}`),

  // ADR-0235/0236 Dashboards view (read-only). Types: ./dashboardTypes.ts.
  listDashboards: () => request<DashboardListResponse>('/api/dashboards'),
  getDashboard: (id: string) =>
    request<DashboardDetailResponse>(`/api/dashboards/${encodeURIComponent(id)}`),
  /** Dry run (ADR-0235 D7 validation, nothing written): the server's verdict + diff inputs. */
  validateDashboardDocument: (body: DashboardWriteRequest) =>
    postJson<DashboardValidateResponse>('/api/dashboards/validate', body),
  /** Validate then store atomically (operate scope, audited). A refusal is a ServeApiError carrying the reason. */
  applyDashboardDocument: (body: DashboardWriteRequest) =>
    accepted(postJson<DashboardApplyResponse>('/api/dashboards/apply', body)),
  getWidgetData: (id: string) =>
    request<WidgetDataResponse>(`/api/dashboard-widgets/${encodeURIComponent(id)}/data`),
  /** The stored file's bytes, verbatim (ADR-0235 D6) — unknown fields survive. */
  async exportDashboardDocument(kind: 'dashboard' | 'widget', id: string): Promise<Blob> {
    const { token, base } = getCfg();
    if (!token) throw new ServeApiError(401, 'no token configured — connect first');
    const prefix = kind === 'dashboard' ? '/api/dashboards' : '/api/dashboard-widgets';
    const res = await sendRequest(`${base}${prefix}/${encodeURIComponent(id)}/export`, withBearer(token));
    if (res.status === 401) throw await refused401(token, base);
    if (!res.ok) {
      let message = `${res.status} ${res.statusText}`;
      try {
        message = bodyMessage(await res.json(), message);
      } catch { /* ignore */ }
      throw new ServeApiError(res.status, message);
    }
    return res.blob();
  },

  getRunFile: (run_id: string, filepath: string) =>
    request<{ filename: string; content: string }>(
      `/api/runs/${encodeURIComponent(run_id)}/file/${filepath.split('/').map(encodeURIComponent).join('/')}`,
    ),

  // ---------- Accountability Spine (ADR-0093/0094/0095, read-only) ----------
  getRunEnergy: (run_id: string) =>
    request<EnergyResponse>(`/api/runs/${encodeURIComponent(run_id)}/energy`),
  getRunLedger: (run_id: string) =>
    request<LedgerResponse>(`/api/runs/${encodeURIComponent(run_id)}/ledger`),
  getRunForensicsTimeline: (run_id: string) =>
    request<ForensicsTimeline>(`/api/runs/${encodeURIComponent(run_id)}/forensics-timeline`),

  // ---------- Trust surfaces (ADR-0173 / ADR-0174, read-only) ----------
  getRunTrustRadar: (run_id: string) =>
    request<TrustRadar>(`/api/runs/${encodeURIComponent(run_id)}/trust-radar`),
  getRunRedactionXray: (run_id: string) =>
    request<XRayReport>(`/api/runs/${encodeURIComponent(run_id)}/redaction-xray`),
  // P6 cost trio — pure POST compute endpoints (nova cost attribute/fairness/usage-breakdown).
  costAttribute: (body: { runs: unknown[]; productive_statuses?: string[] }) =>
    postJson<SpendAttribution>('/api/cost/attribute', body),
  costFairness: (body: { totals: Record<string, Record<string, number>> }) =>
    postJson<FairnessReport>('/api/cost/fairness', body),
  costUsageBreakdown: (body: { usage_totals: Record<string, unknown> }) =>
    postJson<UsageBreakdown>('/api/cost/usage-breakdown', body),
  getRunSafetyCase: (run_id: string, template = 'clymer-generic-v0') =>
    request<SafetyCaseResponse>(`/api/runs/${encodeURIComponent(run_id)}/safety-case`, { template }),
  listAssets: (q: { type?: string; status?: string; limit?: number; offset?: number } = {}) =>
    request<{ count: number; total: number; has_more: boolean; limit: number; offset: number; assets: AssetSummary[] }>('/api/assets', q as Record<string, unknown>),
  getStats: () =>
    request<StatsResult>('/api/stats'),
  getAsset: (id: string) =>
    request<AssetDetail>(`/api/assets/${encodeURIComponent(id)}`),
  // `kind` (run|asset|artifact) pins the start node like the CLI's --kind; without it the
  // store resolves the ref to whichever node kind matches first.
  provenance: (ref: string, depth = 5, edge_type?: string, kind?: string) =>
    request<{ ref: string; depth: number; ancestors: LineageRecord[]; truncated?: boolean; nodes_truncated?: boolean }>(
      `/api/lineage/provenance/${encodeURIComponent(ref)}`,
      { depth, ...(edge_type && edge_type !== 'all' ? { edge_type } : {}), ...(kind ? { kind } : {}) },
    ),
  blastRadius: (ref: string, depth = 5, edge_type?: string, kind?: string) =>
    request<{ ref: string; depth: number; descendants: LineageRecord[]; truncated?: boolean; nodes_truncated?: boolean }>(
      `/api/lineage/blast-radius/${encodeURIComponent(ref)}`,
      { depth, ...(edge_type && edge_type !== 'all' ? { edge_type } : {}), ...(kind ? { kind } : {}) },
    ),
  replayChain: (run_id: string) =>
    request<{ run_id: string; chain: LineageRecord[]; truncated?: boolean }>(`/api/lineage/replay-chain/${encodeURIComponent(run_id)}`),
  edges: (limit = 100) => request<LineageEdgesPage>('/api/lineage/edges', { limit: String(limit) }),
  /** One page of the comparison's pairs; its counts and verdict are of the whole comparison. */
  diff: (run_a: string, run_b: string, offset = 0) =>
    request<unknown>('/api/diff', { run_a, run_b, limit: DIFF_PAGE_ITEMS, offset: offset || undefined }),

  // ---------- Layer B mutations (per ADR-0027 §1) ----------
  registerAsset: (spec_yaml: string, confirmed = true) =>
    accepted(postJson<{ ok: boolean; asset: AssetSummary }>('/api/assets', { spec_yaml, confirmed })),
  evalAsset: (id: string, confirmed = true) =>
    postJson<{ ok: boolean; result: { passed: boolean; suites: Array<{ suite_name: string; passed: boolean; reason?: string }> } }>(
      `/api/assets/${encodeURIComponent(id)}/eval`,
      { confirmed },
    ),
  promoteAsset: (id: string, to_status: string, force = false, confirmed = true) =>
    postJson<{ ok: boolean; asset: AssetSummary }>(
      `/api/assets/${encodeURIComponent(id)}/promote`,
      { to_status, force, actor: 'dashboard', confirmed },
    ),
  exportEvidenceCart: (
    items: Array<{ kind: string; ref: string; added_at: string; added_from?: string; note?: string }>,
    opts: { accept_unresolved?: boolean; expect?: Record<string, unknown> } = {},
  ) => postCart<CartExportOk>('export', {
    items, confirmed: true, accept_unresolved: !!opts.accept_unresolved,
    ...(opts.expect ? { expect: opts.expect } : {}),
  }),
  previewEvidenceCart: (
    items: Array<{ kind: string; ref: string; added_at: string; added_from?: string; note?: string }>,
  ) => postCart<CartPreviewOk>('preview', { items }),
  exportEvidence: (run_id: string, opts: { output_path?: string; key_path?: string; allow_unsafe_skips?: boolean } = {}, confirmed = true) =>
    accepted(postJson<{ ok: boolean; bundle_path: string; size_bytes: number; key_autogenerated?: boolean }>(
      `/api/evidence/${encodeURIComponent(run_id)}`,
      { ...opts, confirmed },
    )),
  forensicReplay: (run_id: string, confirmed = true) =>
    postReplay(`/api/runs/${encodeURIComponent(run_id)}/replay/forensic`, confirmed),
  dryRunReplay: (run_id: string, confirmed = true) =>
    postReplay(`/api/runs/${encodeURIComponent(run_id)}/replay/dry-run`, confirmed),
  semanticReplay: (run_id: string, confirmed = true) =>
    postReplay(`/api/runs/${encodeURIComponent(run_id)}/replay/semantic`, confirmed),
  getReplayability: (run_id: string) =>
    request<ReplayabilityView>(`/api/runs/${encodeURIComponent(run_id)}/replayability`),
  exactReplay: (run_id: string, confirmed = true) =>
    postReplay(`/api/runs/${encodeURIComponent(run_id)}/replay/exact`, confirmed),
  redact: (run_id: string, confirmed = true) =>
    accepted(postJson<{ ok: boolean; findings_count: number; proof_path: string; derived_copies_cleared?: boolean }>(
      `/api/runs/${encodeURIComponent(run_id)}/redact`,
      { confirmed },
    )),
  getRedactionProof: (run_id: string) =>
    request<RedactionProof>(`/api/runs/${encodeURIComponent(run_id)}/redaction-proof`),

  validateRun: (runId: string) =>
    postJson<{ valid: boolean; errors: string[]; run_id: string }>(
      `/api/runs/${encodeURIComponent(runId)}/validate`,
      {},
    ),

  // ---------- asset spec diff (DC-6) ----------
  getAssetDiff: (name: string, fromVersion: string, toVersion: string) =>
    request<AssetDiffResult>(`/api/assets/${encodeURIComponent(name)}/diff`, {
      from_version: fromVersion,
      to_version: toVersion,
    }),

  // ---------- audit log ----------
  audit: (limit = 200, opts?: { cursor?: number; action?: string }) =>
    request<{ count: number; entries: Array<Record<string, unknown>>; next_cursor: number | null }>('/api/audit', {
      limit,
      ...(opts?.cursor != null ? { cursor: opts.cursor } : {}),
      ...(opts?.action ? { action: opts.action } : {}),
    }),

  // ---------- evidence bundles (GET — read-only) ----------
  // Revalidated every time: the server lets a browser keep this list for 30 s, and a bundle
  // written inside that time would stay hidden behind an older one that passes.
  listEvidence: () =>
    request<{ bundles: EvidenceSummary[]; count: number; total?: number; truncated?: boolean }>(
      '/api/evidence', {}, undefined, 'no-cache',
    ),
  getEvidenceDetail: (bundle_id: string) =>
    request<EvidenceDetail>(`/api/evidence/${encodeURIComponent(bundle_id)}`),
  verifyEvidence: (bundle_id: string) =>
    postJson<VerifyResult>(`/api/evidence/${encodeURIComponent(bundle_id)}/verify`, {}),
  /** Single-use, 60 s ticket for one bundle download (the token stays in the header). */
  mintEvidenceDownloadTicket: (bundle_id: string) =>
    postJson<EvidenceDownloadTicket>(
      `/api/evidence/${encodeURIComponent(bundle_id)}/download-ticket`,
      {},
    ),

  // ---------- eval history (v0.9 — ADR-0038) ----------
  getEvalHistory: (assetId: string, limit = 20) =>
    request<EvalHistoryResponse>(`/api/assets/${encodeURIComponent(assetId)}/eval-history`, { limit }),

  // ---------- legal holds (DC-2 — ADR-0031) ----------
  listHolds: () =>
    request<HoldsListResult>('/api/holds'),
  createHold: (registry: string, reason: string, duration_days?: number | null) =>
    postJson<HoldRecord & { audit_recorded?: false }>('/api/holds', { registry, reason, duration_days: duration_days ?? null }),
  releaseHold: (hold_id: string) =>
    postJson<{ released: boolean; hold_id: string; registry: string; audit_recorded?: false }>(
      `/api/holds/${encodeURIComponent(hold_id)}/release`,
      {},
    ),

  // ---------- policy check (DC-5) ----------
  checkPolicy: (input: PolicyInput, explain = false, policySource?: string) =>
    postJson<PolicyDecision>('/api/policy/check', {
      ...input,
      explain,
      ...(policySource ? { policy_source: policySource } : {}),
    }),

  // ---------- asset suggestion engine (C-2) ----------
  getSuggestions: (capsuleLimit = 10) =>
    request<SuggestionsResult>('/api/runs/suggest-register', { capsule_limit: capsuleLimit }),

  // ---------- time-travel lineage (DD-6) ----------
  timeTravelLineage: (ref: string, at: string, depth = 5) =>
    request<{ ref: string; at: string; depth: number; supported: boolean; known?: boolean; ancestors: TimeTravelEdge[]; truncated?: boolean }>(
      `/api/lineage/time-travel/${encodeURIComponent(ref)}`,
      { at, depth },
    ),

  // ---------- DD-7: object capsule store browser ----------
  storageStats: () =>
    request<{
      configured: boolean;
      backend_type: string;
      total_chunks?: number | null;
      total_size_bytes?: number | null;
      worm_score?: number | null;
      manifest_chain_head?: string | null;
      last_put_p99_ms?: number | null;
      /** Whether this server can open the store a metadata rebuild reads. Absent on older servers. */
      rebuild_source?: RebuildSource;
      error?: string;
    }>('/api/storage/stats'),
  storageManifestChain: (limit = 20) =>
    request<{
      configured: boolean;
      /** `false`: this server has no chain it can read, which is not an empty one. */
      available?: boolean;
      unavailable_reason?: string;
      /** The command that reads the chain where its store is configured. */
      command?: string;
      /** The newest record of each chain; `size_bytes` is that record's, not the capsule's. */
      entries: Array<{
        hash: string; run_id: string; timestamp: string; size_bytes: number;
        tenant?: string; version?: number; operation?: string;
      }>;
      /** Records that were not readable: the chain shown is shorter than the store's. */
      unreadable_entries?: number;
      /** The listing of the store was cut: newer entries may be missing. */
      truncated?: boolean;
      /** The read stopped at its time limit: entries are missing. */
      timed_out?: boolean;
      error?: string;
    }>('/api/storage/manifest-chain', { limit }),

  // ---------- DD-2: collector status ----------
  collectorStatus: () =>
    request<{
      detected: boolean;
      /**
       * `false`: a current report. `true`: the only source is a health file nobody
       * has updated recently. `null` or absent: the age cannot be told.
       */
      stale?: boolean | null;
      age_seconds?: number | null;
      spool_lag?: number | null;
      signing_p99_ms?: number | null;
      events_per_sec?: number | null;
      /** @deprecated Always null; the collector exports no such metric. Removed in a future minor release. */
      events_processed_total?: number | null;
      last_heartbeat?: string | null;
      collector_version?: string;
      source?: string;
    }>('/api/infra/collector'),
  // ---------- P7: backup-set status listing (NOVA_BACKUP_DIR) ----------
  backupStatus: () =>
    request<{
      detected: boolean;
      reason?: string;
      directory?: string;
      count?: number;
      truncated?: boolean;
      backups?: Array<{
        filename: string;
        ok: boolean;
        set_id: string | null;
        created_at: string | null;
        profile: string | null;
        nova_version: string | null;
        member_count: number | null;
        member_bytes: number | null;
        archive_bytes: number | null;
        signing_status: string | null;
        error: string | null;
      }>;
    }>('/api/infra/backups'),

  // ---------- rollback (DD-3) ----------
  // Without `toVersion` the server chooses. A 409 body then carries `versions`
  // (RollbackVersion[]): what can be named instead.
  rollbackAsset: (name: string, reason = '', toVersion?: string, assetType?: string) =>
    postJson<{ ok: boolean; result: { archived_version: string; restored_version: string; rollback_id: string; skipped_archived: boolean } }>(
      `/api/assets/${encodeURIComponent(name)}/rollback`,
      {
        reason, actor: 'dashboard', confirmed: true,
        ...(toVersion ? { to_version: toVersion } : {}),
        // A name can be in production as several types; this is the one the user clicked.
        ...(assetType ? { asset_type: assetType } : {}),
      },
    ),

  // ---------- approvals (DD-4) ----------
  getApprovals: (assetId: string) =>
    request<{ asset_id: string; approvals: Array<{ role: string; actor: string; note: string; approved_at: string }>; required: number; supported: boolean; approvals_total?: number; approvals_truncated?: boolean }>(
      `/api/assets/${encodeURIComponent(assetId)}/approvals`,
    ),
  approveAsset: (assetId: string, role: string, note = '', confirmed = true) =>
    postJson<{ ok: boolean; asset_id: string; role: string; result: Record<string, unknown> }>(
      `/api/assets/${encodeURIComponent(assetId)}/approve`,
      { role, note, actor: 'dashboard', confirmed },
    ),

  // ---------- admin: token + role management (DD-8) ----------
  listTokens: () =>
    request<TokensListResult>('/api/admin/tokens'),
  issueToken: (label: string, confirmed = true) =>
    postJson<IssueTokenResult>('/api/admin/tokens', { label, confirmed }),
  revokeToken: (fingerprint: string) =>
    deleteRequest<RevokeTokenResult>(`/api/admin/tokens/${encodeURIComponent(fingerprint)}`),
  listRoles: () =>
    request<RolesListResult>('/api/admin/roles'),

  // ---------- admin: API keys read (ADR-0193) ----------
  adminApiKeys: () =>
    request<AdminApiKeysResult>('/api/admin/api-keys'),

  // ---------- operational alerts (ADR-0192) ----------
  alertsRecent: (limit = 50) =>
    request<AlertsRecentResult>('/api/alerts/recent', { limit }),

  // ---------- NovaSeal maker-checker (ADR-0059) ----------
  sealGetPolicy: () =>
    request<SealPolicyResponse>('/api/seal/policy'),
  sealListProposals: (capsuleId: string) =>
    request<SealProposalSummary[]>(`/api/seal/${encodeURIComponent(capsuleId)}/proposals`),
  sealVerify: (capsuleId: string) =>
    postJson<SealVerifyResponse>(`/api/seal/${encodeURIComponent(capsuleId)}/verify`, {}),
  sealLogVerify: (capsuleId?: string) =>
    request<{ consistent: boolean; entry_count: number; message: string; capsule_included?: boolean; errors?: string[] }>(
      '/api/seal/log/verify',
      capsuleId ? { capsule_id: capsuleId } : {},
    ),
  sealBypass: (capsuleId: string, req: SealBypassRequest) =>
    postJson<SealBypassResponse>(`/api/seal/${encodeURIComponent(capsuleId)}/bypass`, req),

  // ---------- Sigstore keyless signing / verification (v0.44.0 / ADR-0071) ----------
  sigstoreSign: (capsule_id: string, manifest_json?: string) =>
    postJson<{
      ok: boolean; capsule_id: string; bundle_path: string;
      log_index: number | null; identity: string | null; note: string;
    } & SigstoreTrust>('/api/seal/sigstore/sign', { capsule_id, ...(manifest_json ? { manifest_json } : {}) }),

  sigstoreVerify: (capsule_id: string) =>
    postJson<{
      ok: boolean; capsule_id: string; valid: boolean;
      identity: string | null; rekor_log_index: number | null; error: string | null;
      signature_valid?: boolean;
    } & SigstoreTrust>('/api/seal/sigstore/verify', { capsule_id }),

  // ---------- Tool permission events (cap-004) ----------
  getToolPermissionEvents: (run_id: string) =>
    request<{ run_id: string; events: ToolPermissionEventRecord[] }>(`/api/runs/${encodeURIComponent(run_id)}/tool-permission-events`),

  // ---------- Compliance exports (ADR-0054 / ADR-0055 / ADR-0057) ----------
  exportAnnexIV: (run_id: string, deployment_id: string) =>
    request<Record<string, unknown>>('/api/compliance/annex-iv', { run_id, deployment_id }),
  exportNis2: (run_id: string, incident_id: string, phase?: number) =>
    request<Record<string, unknown>>('/api/compliance/nis2', phase ? { run_id, incident_id, phase } : { run_id, incident_id }),
  subjectProof: (subject_id: string) =>
    request<Record<string, unknown>>('/api/compliance/subject-proof', { subject_id }),

  // ---------- Governance: risk classification (v0.16 — ADR-0056) ----------
  classifyFromCapsule: (run_id: string, vocabulary = 'eu-ai-act/2024.1.0') =>
    request<{ run_id: string; vocabulary: string; result: Record<string, unknown>; note: string }>(
      '/api/governance/classify', { run_id, vocabulary }
    ),

  // ---------- Compliance audit (v0.16 — ADR-0061) ----------
  auditMap: (profile: string) =>
    request<{ profile: string; profile_name: string; framework: string; control_count: number; checkers: Array<Record<string, unknown>>; status_meaning?: string }>(
      '/api/compliance/audit/map', { profile }
    ),
  auditReport: (run_id: string, profile: string) =>
    postJson<Record<string, unknown>>('/api/compliance/audit/report', { run_id, profile }),

  // ---------- Examiner export (v0.16 — ADR-0061/0062) ----------
  exportExaminer: (run_id: string, format: 'bagit' | 'pccp' | 'iso42001') =>
    postJson<{ ok: boolean; format: string; run_id: string; output_path: string; size_bytes: number; note: string }>(
      `/api/compliance/examiner/${format}`, { run_id }
    ),

  // ---------- DB-KG-1: Capsule Knowledge Graph (v0.18.0 — ADR-0067) ----------
  kgStatus: () =>
    request<{ store: string; store_health: string; db_path: string; edge_count: number; node_counts?: Record<string, number>; note?: string; left_out_count?: number; left_out?: Array<{ capsule: string; reason: string; since: string }> }>(
      '/api/kg/status'
    ),
  kgTopology: (max_nodes = 500) =>
    request<{
      ok: boolean;
      nodes: Array<{ id: string; type: string; name?: string; provider?: string; url?: string }>;
      edges: Array<{ src: string; src_type: string; dst: string; dst_type: string; edge_type: string; call_count: number; confidence: number }>;
      node_counts: Record<string, number>;
      edge_counts: Record<string, number>;
      truncated?: boolean;
      truncated_reason?: string[];
      note?: string;
      error?: string;
    }>('/api/kg/topology', { max_nodes }),
  kgAgentEdges: (agent_id: string) =>
    request<{
      agent_id: string;
      models: Array<{ model_id: string; provider: string; call_count: number; confidence: number }>;
      tools: Array<{ tool_id: string; tool_name: string; call_count: number; confidence: number }>;
      mcp_servers: Array<{ server_id: string; server_name: string; call_count: number }>;
      /** Sent only when a list is cut at the server's row limit. */
      truncated?: boolean;
    }>(`/api/kg/agents/${encodeURIComponent(agent_id)}/edges`),

  // ---------- DB-CAP-1: Capture-level policy (v0.18.0 — cap-004) ----------
  captureLevelGet: () =>
    // `tiers` is the designed field allowlist — NOT applied by any capture path
    // (`allowlist_enforced: false`); `enforcement[level].enforced` says whether choosing
    // the level changes capture today (only forensic / air_gapped do — ADR-0066 Am.1).
    request<CaptureLevelInfo>(
      '/api/policy/capture-level'
    ),
  captureLevelSet: (level: string) =>
    postJson<{ ok: boolean; level: string; instruction: string; note: string }>(
      '/api/policy/capture-level', { level }
    ),

  // ---------- DB-ERA-1: GDPR erasure (real execution per ADR-0210 — experimental) ----------
  erasureRequest: (subject_id: string, reason: string = 'gdpr_art_17', confirmed = true) =>
    // A FAILED erasure is an HTTP 404/500 with ok:false and a `detail` string, and a HELD one (an
    // active legal hold kept the DEK, GDPR Art.17(3)(e)) is a 409 `legal_hold_active` of the same
    // shape, so postJson throws ServeApiError (shown by GdprErasurePanel). A resolved value is therefore ok:true; `erased` is true
    // only for COMPLETED (a DEFERRED retention-window request erases nothing yet).
    postJson<{ ok: true; erased: boolean; audit_recorded?: false; not_erased?: string[]; unreadable_keys?: number; key_text_may_remain?: boolean; key_copies_may_remain?: number; cap003_enabled: boolean; crypto_shred_available?: boolean; reattached: boolean; request: { request_id: string; subject_sha256: string; state: string; reason: string; requested_at: string; executed_at: string | null; capsule_ids: string[]; receipt: Record<string, unknown> | null; receipt_sha256: string | null; error_class: string | null; error_detail: string | null } }>(
      '/api/compliance/erasure/request', { subject_id, reason, confirmed }
    ),
  erasureStatus: (subject_id?: string) =>
    request<ErasureStatus>(
      '/api/compliance/erasure/status', subject_id ? { subject_id } : {}
    ),

  // ---------- DB-STG-1: Storage operations (v0.18.0 — cap-009/003) ----------
  storageValidate: (endpoint?: string, bucket: string = 'nova-capsules') =>
    request<{ ok: boolean; endpoint: string | null; bucket: string; result?: Record<string, unknown>; error?: string; error_class?: string }>(
      '/api/storage/validate', { ...(endpoint ? { endpoint } : {}), bucket }
    ),
  storageInspect: (run_id: string) =>
    request<{ run_id: string; audit_object_key: string; pii_object_key: string | null; cap003_enabled: boolean; note: string }>(
      `/api/storage/inspect/${encodeURIComponent(run_id)}`
    ),

  capsuleVerify: (runId: string) =>
    postJson<CapsuleVerifyResult>(`/api/runs/${encodeURIComponent(runId)}/verify`, {}),

  lineageEmitOpenLineage: (runId: string) =>
    request<OpenLineageExportResult>(`/api/lineage/${encodeURIComponent(runId)}/emit-openlineage`),

  registerFromSuggestion: (specYaml: string) =>
    postJson<{ ok: boolean; name?: string; error?: string }>('/api/assets/register-from-yaml', { spec_yaml: specYaml }),

  // ---------- DB-COST-1: Cost report (v0.19.0 — cap-002) ----------
  costPricing: () =>
    request<{ pricing: Array<{ model: string; input_price_per_1k_usd: number; output_price_per_1k_usd: number; cached_price_per_1k_usd: number | null }>; source: string; note: string }>(
      '/api/cost/pricing'
    ),
  costReport: (params: { run_id?: string; days?: number } = {}) =>
    request<{
      ok: boolean;
      backend: string;
      reason?: string;
      clickhouse_url?: string;
      run_id: string | null;
      days: number;
      /** `cost_usd`, or the whole block, is null when the server can state no total. */
      totals: { input_tokens: number | null; completion_tokens: number | null; cost_usd: number | null; calls_without_tokens?: number; unreadable_runs?: number } | null;
      by_model: Array<Record<string, unknown>>;
      unpriced_models?: string[];
      aggregate?: CostAggregate;
      note: string;
      runs_with_capture_gaps?: number;
      capture_gaps_unchecked_runs?: number;
    }>('/api/cost/report', params as Record<string, unknown>),

  // ---------- DB-SCH-1: Schema list (v0.19.0 — cap-001) ----------
  schemaList: () =>
    request<{
      schema_version: string;
      spec_path: string;
      event_types: string[];
      event_type_count: number;
      categories: Record<string, string[]>;
      pydantic_models: Array<{ name: string; fields: string[]; description: string }>;
      note: string;
    }>('/api/schema/list'),

  // ---------- v0.19.0: KG init / ingest ----------
  kgInit: () =>
    postJson<{ ok: boolean; db_path: string; note: string; error?: string }>(
      '/api/kg/init', {}
    ),
  // Whether the events count as NovaSeal-verified is read by the server from the capsule's own
  // seal; the request carries no such claim (review frontend-dashboard-10).
  kgIngest: (capsule_path: string) =>
    postJson<{ ok: boolean; ingested: number; skipped: number; written: number; novaseal_verified?: boolean; capsule_path: string; kg_path: string; note: string; error?: string }>(
      '/api/kg/ingest', { capsule_path }
    ),
  // Read-only analyses of one run's lineage. They mirror `nova kg detect`, `nova kg attack-path`
  // and `nova kg blast-radius`; a run id resolves in the server's capsule directory.
  kgDetect: (capsule_path: string, top = 5) =>
    postJson<KgDetectAnswer>('/api/kg/detect', { capsule_path, top }),
  kgAttackPath: (args: { capsule_path: string; from_entity: string; to_entity: string; max_depth: number }) =>
    postJson<KgAttackPathAnswer>('/api/kg/attack-path', args),
  kgBlastRadius: (args: { capsule_path: string; entity: string; upstream: boolean; max_depth: number }) =>
    postJson<KgBlastRadiusAnswer>('/api/kg/blast-radius', args),
  kgIngestAll: (capsule_base?: string) =>
    postJson<{ ok: boolean; total: number; newly_ingested: number; skipped: number; failed: number; capsule_base?: string; error?: string }>(
      '/api/kg/ingest-all', capsule_base ? { capsule_base } : {}
    ),
  kgQuery: (agent_id: string) =>
    request<{
      ok: boolean;
      agent_id: string;
      models: Array<{ model_id: string; provider: string; call_count: number; confidence: number }>;
      tools: Array<{ tool_id: string; tool_name: string; call_count: number; confidence: number }>;
      /** Sent only when one of the agent's lists, MCP servers included, is cut. */
      truncated?: boolean;
      error?: string;
    }>('/v1/kg/query', { agent_id }),
  kgAudit: () => request<KgAudit>('/v1/kg/audit'),
  kgEntityQueueList: () =>
    request<{ ok: boolean; count: number; items: Array<Record<string, unknown>>; total?: number; truncated?: boolean }>(
      '/api/kg/entity-queue'
    ),
  kgEntityQueueStats: () =>
    request<{ ok: boolean; pending: number; approved: number; rejected: number }>(
      '/api/kg/entity-queue/stats'
    ),
  kgEntityQueueApprove: (item_id: string, canonical: string, resolved_by = 'dashboard') =>
    postJson<{ ok: boolean; item_id: string; canonical: string }>(
      `/api/kg/entity-queue/${encodeURIComponent(item_id)}/approve`, { canonical, resolved_by }
    ),
  kgEntityQueueReject: (item_id: string, resolved_by = 'dashboard') =>
    postJson<{ ok: boolean; item_id: string; status: string }>(
      `/api/kg/entity-queue/${encodeURIComponent(item_id)}/reject`, { resolved_by }
    ),
  kgAliasList: (canonical?: string) =>
    request<{
      ok: boolean;
      count: number;
      aliases: Array<{ alias: string; canonical: string; entity_type: string; confidence: number; source: string; created_at: string }>;
    }>('/api/kg/aliases', canonical ? { canonical } : {}),
  kgAliasRegister: (alias: string, canonical: string, entity_type: string, registered_by = 'dashboard') =>
    postJson<{ ok: boolean; alias: string; canonical: string; entity_type: string; error?: string }>(
      '/api/kg/aliases', { alias, canonical, entity_type, registered_by }
    ),

  // ---------- v0.19.0: run utilities ----------
  newRunId: () =>
    request<{ run_id: string; env_var: string; cli_cmd: string; note: string }>(
      '/api/admin/new-run-id'
    ),
  getRunChildren: (runId: string) =>
    request<{ run_id: string; status: string | null; exit_code: number | null; child_count: number; children: Array<{ run_id: string; status: string | null; edge_type: string | null; exit_code: number | null; seal_invalid?: boolean }>; skipped_lines?: number; seal_status?: string; seal_reason?: string }>(
      `/api/runs/${encodeURIComponent(runId)}/children`
    ),
  validateDistributed: (runId: string) =>
    postJson<{ ok: boolean; status: string; message: string; exit_code: number; run_id: string; seal_status?: string; seal_reason?: string }>(
      `/api/runs/${encodeURIComponent(runId)}/validate-distributed`, {}
    ),

  // ---------- v0.20.0: unregister, doctor, policy test/explain, audit extensions ----------
  unregisterAsset: (name: string, version: string, force = false) =>
    deleteRequest<{ ok: boolean; name: string; version: string; snapshot: Record<string, unknown> }>(
      `/api/assets/${encodeURIComponent(name)}/${encodeURIComponent(version)}`,
      force ? { force: 'true' } : {},
    ),

  serverVersion: () => request<ServerVersionInfo>('/api/version'),

  /** `deadline` gives up after SERVE_DEADLINE_MS; other readers keep waiting. */
  doctor: ({ deadline = false }: { deadline?: boolean } = {}) => {
    const read = (signal?: AbortSignal) => request<{
      ok: boolean;
      checks: Array<{ name: string; ok: boolean; detail: string; db_path?: string }>;
      // Optional extras (`nova doctor --check-extras` as data). Absent on older
      // servers; read through lib/capabilities.ts, never as "missing".
      extras?: Array<{ name: string; installed: boolean; requires?: string[]; missing?: string[]; install?: string }>;
    }>('/api/doctor', {}, signal);
    return deadline ? withDeadline(read) : read();
  },

  policyTest: (bundlePath?: string) =>
    postJson<{ ok: boolean; exit_code?: number; output: string; bundle_path?: string; backend?: string; reason?: string }>(
      '/api/policy/test', bundlePath ? { bundle_path: bundlePath } : {}
    ),

  policyExplain: (decisionId: string) =>
    request<{ ok: boolean; decision_id: string; entries: Array<Record<string, unknown>>; count: number }>(
      '/api/policy/explain', { decision_id: decisionId }
    ),

  policyRecentDecisions: (limit = 50) =>
    request<{ decision_ids: string[] }>('/api/policy/recent-decisions', { limit }),

  auditCoverage: (profile = 'nist-ai-rmf', threshold = 0.8) =>
    request<{
      profile: string; overall_score: number; threshold: number; threshold_met: boolean;
      // gate_passed = score >= threshold AND no blocking finding; optional (absent on an older server).
      // seal_invalid blocks; seal_unbound (a valid seal that does not bind the evidence streams)
      // integrity_not_established (no seal) and capture_incomplete (capsule not scored) are
      // listed but never gate.
      gate_passed?: boolean;
      findings?: Array<{ code: 'seal_invalid' | 'seal_unbound' | 'integrity_not_established' | 'capture_incomplete' | (string & {}); capsule_id: string; message: string }>;
      capsule_count: number; total_controls: number; covered_controls: number;
      partial_controls: number; missing_controls: number;
      coverages: Array<Record<string, unknown>>;
      status_meaning?: string;
    }>('/api/compliance/audit/coverage', { profile, threshold: String(threshold) }),

  auditBundle: (profile = 'nist-ai-rmf') =>
    postJson<{ ok: boolean; profile: string; report_id: string; overall_score: number; filename: string; content_base64: string; size_bytes: number; status_meaning?: string }>(
      '/api/compliance/audit/bundle', { profile }
    ),

  auditVerify: (report: Record<string, unknown>) =>
    // Schema check only: `valid` means well-formed; score and seal flag are the report's claims.
    postJson<{ ok: boolean; valid: boolean; checked?: 'schema'; report_id?: string; profile?: string; overall_score?: number; claimed_evidence_seal_verified?: boolean; note?: string; status_meaning?: string; errors: string[] }>(
      '/api/compliance/audit/verify', { report }
    ),

  // ---------- v0.26.0: OWASP assurance, MCP scanner, adapter registry ----------
  assureRun: (runId: string, capsulePath?: string) =>
    request<{
      run_id?: string;
      overall_status?: string;
      pass_count?: number;
      fail_count?: number;
      warn_count?: number;
      skip_count?: number;
      not_assessed?: string[];
      integrity?: string;
      integrity_detail?: string[];
      signer_trust?: string;
      completeness?: string;
      completeness_detail?: string[];
      results?: Array<{ check_id: string; category: string; status: string; message: string }>;
      ok?: boolean;
      backend?: string;
      reason?: string;
      error?: string;
    }>(
      `/api/assure/${encodeURIComponent(runId)}`,
      capsulePath ? { capsule_path: capsulePath } : {},
    ),

  mcpScan: (manifest: Record<string, unknown>, threshold = 'HIGH') =>
    postJson<{
      server_name: string;
      overall_risk_level: string;
      incomplete?: string[];
      total_findings: number;
      tools: Array<{
        tool_name: string;
        risk_score: number;
        highest_severity: string;
        findings: Array<{ category: string; severity: string; rule_id: string; message: string; evidence: string; tool_name: string }>;
      }>;
    }>('/api/mcp/scan', { manifest, threshold }),

  mcpRiskReport: (manifest: Record<string, unknown>) =>
    postJson<{
      ok: boolean;
      server_name?: string;
      overall_risk_level?: string;
      incomplete?: string[];
      total_findings?: number;
      tools?: Array<{
        tool_name: string;
        risk_score: number;
        highest_severity: string;
        findings: Array<{ category: string; severity: string; rule_id: string; message: string; evidence: string }>;
      }>;
      note?: string;
    }>('/api/mcp/risk-report', { manifest }),

  listAdapters: () =>
    request<{
      // `extra` is a real novafabric extra or null; `framework_installed` and
      // `install` are absent on servers older than the #283 fix.
      adapters: Array<{
        id: string; module: string; function: string; framework: string;
        extra: string | null; available: boolean;
        package?: string; framework_installed?: boolean; install?: string;
      }>;
      count: number;
    }>('/api/adapters'),

  validateSpec: (spec_yaml: string) =>
    postJson<{ ok: boolean; valid: boolean; errors: string[]; note: string }>(
      '/api/validate-spec', { spec_yaml }
    ),

  assetReport: (format: 'markdown' | 'json' = 'json') =>
    request<{ ok: boolean; format: string; content: string; note: string }>(
      '/api/report', { format }
    ),

  // ---------- v0.27.0: capsule delete ----------
  deleteRun: (run_id: string, force = false) =>
    accepted(deleteRequest<{ ok: boolean; run_id: string; note: string; not_erased?: string[]; residue?: string }>(
      `/api/runs/${encodeURIComponent(run_id)}`,
      force ? { force: 'true' } : {},
    )),

  // ---------- v0.27.0: admin completions (assign/revoke-role, capsule-migrate) ----------
  assignRole: (subject: string, role: string) =>
    postJson<{ ok: boolean; subject: string; role: string; assigned_by?: string }>(
      '/api/admin/roles', { subject, role }
    ),

  revokeRole: (subject: string, role: string) =>
    deleteRequest<{ ok: boolean; subject: string; role: string }>(
      `/api/admin/roles/${encodeURIComponent(subject)}/${encodeURIComponent(role)}`, {}
    ),

  capsuleMigrate: (source: string, output: string) =>
    postJson<{
      ok: boolean;
      source: string;
      output: string;
      files_migrated?: number;
      files_updated?: string[];
      lineage_edge_id?: string;
      note: string;
    }>('/api/capsule-migrate', { source, output }),

  // ---------- v0.27.0: lineage import + eval compare ----------
  lineageImport: (capsule_path: string) =>
    postJson<{ ok: boolean; capsule_path: string; imported: number; skipped: number; file_count: number; note: string; seal_invalid_runs?: string[]; invalid_runs?: string[]; folders_without_capsule_yaml?: string[]; folders_unreadable?: string[]; folders_with_running_capture?: string[] }>(
      '/api/lineage/import', { capsule_path }
    ),

  evalCompare: (baseline_json: string, candidate_json: string, alpha = 0.05, min_samples = 5) =>
    postJson<{
      ok: boolean;
      suite_id?: string;
      regression_detected?: boolean;
      /** False: different suites, suite versions or images, a missing baseline metric, or a non-finite value. */
      comparable?: boolean;
      missing_metrics?: string[];
      summary?: string;
      metrics?: Array<{ name: string; baseline_value: number; candidate_value: number; delta: number; relative_delta: number; p_value: number | null; significant: boolean }>;
    }>('/api/eval/compare', { baseline_json, candidate_json, alpha, min_samples }),

  // ---------- v0.34.0: EU AI Act Art.12 ----------
  euaiactStatus: () =>
    request<{
      ok: boolean; high_risk: boolean; provider_mode: boolean;
      /** The retention NovaFabric applies to capsules (6, or 120 in provider mode). */
      retention_months: number;
      /** The Act's log floor: 6 months, Art. 19(1) / Art. 26(6). Absent on an older server. */
      log_retention_floor_months?: number;
      /** 120 (Art. 18(1) documentation, not logs) in provider mode, else null. */
      documentation_retention_months?: number | null;
      deadline: string; note: string;
    }>(
      '/api/compliance/euaiact/status'
    ),

  euaiactExport: (from_date?: string, to_date?: string) =>
    postJson<{
      ok: boolean;
      records: Array<{
        run_id: string;
        created_at?: string;
        status?: string;
        logging_event_type?: string[];
        /** Event types the capsule only hints at; not counted. Absent on an older server. */
        unverified_event_types?: Array<{ event_type: string; basis: string }>;
        not_examined?: string[];
        manifest_error?: string;
        /** Why the capture stopped part way. Absent on a whole capture and on an older server. */
        capture_incomplete?: string;
      }>;
      incomplete_records?: number;
      /** Directories left out of `records`. Absent when none were, and on an older server. */
      skipped_directories?: {
        count: number; names: string[]; reason: string;
        damaged?: { count: number; names: string[] };
      };
      count: number;
      retention_months: number;
      log_retention_floor_months?: number;
      documentation_retention_months?: number | null;
      mode: string;
    }>(
      '/api/compliance/euaiact/export',
      { ...(from_date ? { from_date } : {}), ...(to_date ? { to_date } : {}) }
    ),

  // ---------- v0.34.0: RO-Crate export ----------
  exportRoCrate: (run_id: string) =>
    postJson<{ ok: boolean; run_id: string; filename: string; zip_base64: string; size_bytes: number; note: string }>(
      '/api/compliance/export/rocrate', { run_id }
    ),

  // ---------- v0.34.0: PROV-JSON lineage export ----------
  exportProvJson: (run_id: string) =>
    postJson<{ ok: boolean; run_id: string; document: object; note: string }>(
      '/api/lineage/export-prov', { run_id }
    ),

  // ---------- v0.34.0: C2PA manifest export ----------
  exportC2pa: (run_id: string, include_training_mining = false) =>
    postJson<{ ok: boolean; run_id: string; manifest: object; note: string }>(
      '/api/compliance/export/c2pa', { run_id, include_training_mining }
    ),

  // ---------- GDPR RoPA export (cap-007) ----------
  exportRopa: (run_id: string, controller_name = '', controller_contact = '') =>
    postJson<{
      ok: boolean; run_id: string; document: object;
      completeness: string; missing_fields: string[]; note: string;
    }>(
      '/api/compliance/export/ropa', { run_id, controller_name, controller_contact }
    ),

  // ---------- AI-SBOM export (cap-008, CycloneDX 1.6) ----------
  exportAibom: (run_id: string) =>
    postJson<{
      ok: boolean; run_id: string; bom_format: string; serial_number: string;
      component_count: number;
      datasets_left_out?: number; components_left_out?: number;
      components: Array<{ type: string; name: string; version: string; description: string; licenses: object[]; properties: object[] }>;
      generated_at: string; note: string;
    }>(
      '/api/compliance/export/aibom', { run_id }
    ),

  // ---------- NIST AI RMF export (cap-009) ----------
  exportNistRmf: (run_id: string) =>
    postJson<{
      ok: boolean; run_id: string; overall_score: number | null; risk_level: string;
      govern_score?: number | null; map_score?: number | null;
      measure_score?: number | null; manage_score?: number | null;
      metrics: Array<{ metric_id: string; name: string; rmf_function: string; value: number | null; unit: string }>;
      missing_evidence: string[]; generated_at: string; note: string;
    }>(
      '/api/compliance/export/nist-rmf', { run_id }
    ),

  // ---------- AIBOM status (nova aibom status — cap-008) ----------
  aibomStatus: () =>
    request<{
      ok: boolean; regulation: string; cra_deadline: string; spec_version: string;
      capsule_directory: string; total_capsules: number; capsules_with_aibom: number;
      capsules_missing_aibom: number; capsules_invalid_aibom: number;
      capsules_sealed_without_aibom: number;
      capsules_left_out?: number;
      coverage_status: 'no_capsules' | 'partial' | 'complete'; note: string;
    }>('/api/aibom/status'),

  // ---------- PII DEK crypto-shredding (nova pii erase — ADR-0069) ----------
  // Without `retention_months` the server applies its own window (JSON drops the key).
  piiErase: (subject_id: string, capsule_ids: string[] = [], retention_months?: number) =>
    postJson<{
      ok: boolean; subject_id: string; erased: boolean;
      receipt: object; note: string; error?: string; not_erased?: string[];
      /** Other keys that stay: their subject cannot be read, so each may be this subject's. */
      unreadable_keys?: number;
      /** The text of the destroyed key may still be in the files of the key store. */
      key_text_may_remain?: boolean;
      /** Files that may still hold a copy of the key. */
      key_copies_may_remain?: number;
      retention_window?: { months: number; source: string };
      /** False when the erasure's audit record could not be written. */
      audit_recorded?: boolean;
    }>('/api/compliance/pii/erase', { subject_id, capsule_ids, retention_months }),

  // ---------- HIPAA Safe Harbor proof (nova export-hipaa-proof) ----------
  exportHipaaProof: (run_id: string) =>
    postJson<{
      ok: boolean; run_id: string; proof_digest: string; disclaimer: string;
      assessed_at: string; identifier_count: number;
      categories: Array<{ id: string; name: string; status: string; evidence_source: string | null }>;
    }>('/api/compliance/export/hipaa-proof', { run_id }),

  // ---------- v0.46.0 dashboard parity gap closure (12 CLI capabilities) ----------

  // nova eval list
  evalSuites: () =>
    request<{
      ok: boolean; entry_point_group: string;
      suites: Array<{ suite_id: string; version: string | null; oci_digest: string | null; entry_point: string; error?: string }>;
    }>('/api/eval/suites'),

  // nova eval run
  evalRun: (run_id: string, suite: string, config: Record<string, string> = {}) =>
    postJson<{
      ok: boolean;
      result: {
        suite_id: string; suite_version: string; oci_digest: string | null;
        capsule_id: string; passed: boolean;
        metrics: Array<{ name: string; value: number; threshold: number; unit: string; passed: boolean }>;
      };
    }>('/api/eval/run', { run_id, suite, config }),

  // nova policy list
  policyList: (namespace?: string) =>
    request<{
      ok: boolean; bundle_path: string;
      rego_files: Array<{ file: string; size_bytes: number }>;
      policy_db: string;
      signed_policies: Array<{ version: number; namespace: string; created_at: string }>;
      /** Sent only when `signed_policies` is cut at the server's row limit. */
      truncated?: boolean;
    }>('/api/policy/list', namespace ? { namespace } : {}),

  // nova policy sign
  policySign: (args: {
    key_path: string; cert_path: string;
    proposer_subjects: string[]; approver_subjects: string[];
    bypass_valid_hours?: number; db_path?: string;
  }) =>
    postJson<{
      ok: boolean; version: number; proposers: string[]; approvers: string[];
      bypass_valid_hours: number; policy_db: string;
    }>('/api/policy/sign', args),

  // nova classify list-vocabularies
  governanceVocabularies: () =>
    request<{
      ok: boolean;
      vocabularies: Array<{ framework: string; version: string; reference: string; path: string }>;
    }>('/api/governance/vocabularies'),

  // nova classify run (manual record)
  classifyManual: (args: {
    name: string; description: string; use_case_domain: string; deployment_context: string;
    uses_biometrics?: boolean; affects_fundamental_rights?: boolean; is_general_purpose?: boolean;
  }) =>
    postJson<{ ok: boolean; classification: Record<string, unknown> }>(
      '/api/governance/classify-manual', args
    ),

  // nova aibom generate [--all] [--force]
  aibomGenerate: (args: { run_id?: string; all?: boolean; force?: boolean }) =>
    postJson<{
      ok: boolean; written: number; skipped: number; failed: number;
      errors?: string[]; path?: string;
      datasets_left_out?: number; components_left_out?: number;
    }>('/api/aibom/generate', args),

  // nova ingest-capsule <id> | --all
  ingestCapsule: (args: { run_id?: string; all?: boolean }) =>
    postJson<{ ok: boolean; indexed?: number; found?: boolean; is_new?: boolean }>(
      '/api/ingest-capsule', args
    ),

  // nova run show --with-children
  runTree: (run_id: string) =>
    request<{
      ok: boolean; root: CapsuleTreeNode; total_nodes: number; orphans: CapsuleTreeNode[];
    }>(`/api/runs/${encodeURIComponent(run_id)}/tree`),

  // nova run lineage [--edge-types]
  runSpoolLineage: (run_id: string, edge_types?: string) =>
    request<{
      ok: boolean; run_id: string; edge_types_filter: string[] | null;
      edges: Array<Record<string, unknown>>; count: number; skipped_lines?: number;
      seal_status?: string; seal_reason?: string;
    }>(`/api/runs/${encodeURIComponent(run_id)}/run-lineage`, edge_types ? { edge_types } : {}),

  // nova lineage-store profile
  lineageStoreProfile: (args: { target?: string; node_size?: string; rf?: number; image_tag?: string } = {}) =>
    request<{ ok: boolean; target: string; profile_yaml: string }>(
      '/api/lineage-store/profile',
      Object.fromEntries(
        Object.entries(args).filter(([, v]) => v !== undefined && v !== '')
      ) as Record<string, string | number>
    ),

  // nova scan-secrets [--fail-on]
  scanSecrets: (run_id: string, fail_on?: string) =>
    request<{
      ok: boolean; run_id: string;
      findings_count: { total?: number; by_severity?: Record<string, number> };
      findings: Array<{ rule_id: string; severity: string; target_ref: string; redaction_strategy: string }>;
      fail_on: string | null; triggered: boolean; triggered_count: number;
      proof_not_covered_by_seal?: boolean;
      outside_seal_files?: string[];
      tampered_files?: string[];
      not_scanned?: string[];
    }>(`/api/runs/${encodeURIComponent(run_id)}/scan-secrets`, fail_on ? { fail_on } : {}),

  // ========== Dashboard CLI-coverage expansion (v0.55) ==========

  // nova incident open/list/status/export
  incidentList: (limit?: number) =>
    request<{ ok: boolean; count?: number; incidents: IncidentView[]; error?: string; open_access?: IncidentOpenAccess }>(
      '/api/incidents', limit ? { limit } : {},
    ),
  incidentOpen: (args: { title: string; classification: string; severity: string; occurred_at?: string; aware_at?: string; run_ids?: string[] }) =>
    postJson<{ ok: boolean; incident?: IncidentView; error?: string }>('/api/incidents', args),
  incidentGet: (id: string) =>
    request<{ ok: boolean; incident?: IncidentView; error?: string }>(`/api/incidents/${encodeURIComponent(id)}`),
  // from_status is the status on screen: the server refuses (409) if it has moved.
  incidentTransition: (id: string, to_status: string, from_status: string) =>
    postJson<{ ok: boolean; incident?: IncidentView; error?: string }>(`/api/incidents/${encodeURIComponent(id)}/transition`, { to_status, from_status }),
  incidentExport: (id: string, fmt: 'aim' | 'nis2' = 'aim') =>
    request<{ ok: boolean; format: string; report: Record<string, unknown>; error?: string }>(`/api/incidents/${encodeURIComponent(id)}/export`, { fmt }),

  // nova diagnose (ADR-0084)
  diagnose: (run_id: string) =>
    request<{ ok: boolean; run_id: string; attribution?: Record<string, unknown>; error?: string }>(
      `/api/runs/${encodeURIComponent(run_id)}/diagnose`,
    ),

  // nova evidence completeness / bind (ADR-0087)
  evidenceCompleteness: (run_id: string) =>
    request<{ ok: boolean; run_id: string; assertion?: Record<string, unknown>; error?: string;
      seal_status?: string; seal_reason?: string }>(
      `/api/evidence/completeness/${encodeURIComponent(run_id)}`,
    ),
  evidenceBind: (run_id: string, profile = 'nist-ai-rmf') =>
    postJson<{ ok: boolean; run_id: string; profile: string; count: number; bindings: Array<Record<string, unknown>>; error?: string }>(
      `/api/evidence/${encodeURIComponent(run_id)}/bind`, { profile },
    ),

  // nova seal ratchet init/rotate/status (ADR-0089)
  ratchetStatus: (node_id: string) =>
    request<{ ok: boolean; state?: Record<string, unknown>; registry_epochs?: number[]; error?: string }>(
      '/api/seal/ratchet/status', { node_id },
    ),
  ratchetInit: (node_id: string) =>
    postJson<{ ok: boolean; state?: Record<string, unknown>; error?: string }>('/api/seal/ratchet/init', { node_id }),
  ratchetRotate: (node_id: string) =>
    postJson<{ ok: boolean; state?: Record<string, unknown>; error?: string }>(
      '/api/seal/ratchet/rotate', { node_id, confirmed: true },
    ),

  // nova daemon status (ADR-0092)
  daemonStatus: () =>
    withDeadline((signal) => request<{ ok: boolean; alive: boolean; socket_path?: string; error?: string }>(
      '/api/ops/daemon-status', {}, signal,
    )),

  // nova export-system-card (ADR-0085)
  exportSystemCard: (run_id: string) =>
    postJson<{ ok: boolean; run_id: string; card?: Record<string, unknown>; sealed?: Record<string, unknown>; public_key_pem?: string; error?: string }>(
      `/api/runs/${encodeURIComponent(run_id)}/export-system-card`, {},
    ),

  // nova rebuild-metadata-db (FR-04) — gated, destructive
  rebuildMetadataDb: (args: { prefix?: string; backend?: string; target_db?: string } = {}) =>
    postJson<{ ok: boolean; target_db?: string; capsules_found?: number; time_to_replay_seconds?: number; integrity_warnings?: string[]; error?: string }>(
      '/api/admin/rebuild-metadata-db', { ...args, confirmed: true },
    ),

  // P8 safe mutation — rebuild the runs_cache index from capsules (idempotent, lossless).
  reindexRuns: () =>
    postJson<{ ok: boolean; reindexed?: number; total?: number; error?: string }>(
      '/api/admin/reindex-runs', { confirmed: true },
    ),
  // P10 safe mutation — re-seed the live topology store from capsules (idempotent merge).
  topologySeed: () =>
    postJson<{ agents_added?: number; edges_added?: number; errors?: string[] }>(
      '/api/topology/seed', {},
    ),

  reports: {
    async fetch(
      type: string,
      params: Record<string, string | undefined>,
      format: 'json' | 'csv' = 'json',
    ): Promise<{ columns: string[]; rows: Record<string, unknown>[]; count: number } | Blob> {
      const { token, base } = getCfg();
      if (!token) throw new ServeApiError(401, 'no token configured — connect first');
      const sp = new URLSearchParams({ format });
      for (const [k, v] of Object.entries(params)) {
        if (v !== undefined && v !== '') sp.set(k, v);
      }
      const res = await sendRequest(`${base}/api/reports/${type}?${sp.toString()}`, withBearer(token));
      if (res.status === 401) throw await refused401(token, base);
      if (!res.ok) {
        throw new ServeApiError(res.status, `report ${type} failed: ${res.status}`);
      }
      if (format === 'csv') return res.blob();
      return res.json() as Promise<{ columns: string[]; rows: Record<string, unknown>[]; count: number }>;
    },

    /** Report registry catalog: filters + chart specs (ADR-0200/0201). */
    catalog: () =>
      request<{
        reports: {
          report_id: string;
          title: string;
          audience: string;
          filter_keys: string[];
          required_filters: string[];
          chart: {
            kind: 'line' | 'bar' | 'stacked-bar' | 'multi-line';
            x: string;
            y: string[];
            colors: string[];
            title: string;
            requires_filters: string[];
          } | null;
        }[];
      }>('/api/reports/catalog'),

    /** Self-contained HTML/PDF report artifact. 501 = WeasyPrint absent. */
    async export(
      type: string,
      params: Record<string, string | undefined>,
      format: 'html' | 'pdf',
    ): Promise<Blob> {
      const { token, base } = getCfg();
      if (!token) throw new ServeApiError(401, 'no token configured — connect first');
      const sp = new URLSearchParams({ format });
      for (const [k, v] of Object.entries(params)) {
        if (v !== undefined && v !== '') sp.set(k, v);
      }
      const res = await sendRequest(
        `${base}/api/reports/${encodeURIComponent(type)}/export?${sp.toString()}`,
        withBearer(token),
      );
      if (res.status === 401) throw await refused401(token, base);
      if (!res.ok) {
        let detail = `report export failed: ${res.status}`;
        try {
          detail = bodyMessage(await res.json(), detail);
        } catch { /* non-JSON error body */ }
        throw new ServeApiError(res.status, detail);
      }
      return res.blob();
    },
  },
};
