/**
 * Trust Center — safe JSON export of one verification (issue #271).
 *
 * Pure: builds, in the browser, a JSON copy of what the dashboard server
 * reported for `POST /api/runs/{id}/verify`. It is a record for a review
 * ticket, labelled as a copy of the server's report — not an independent
 * proof; the offline `nova verify` commands it carries are the proof.
 *
 * What it carries, and only that: check ids, names, statuses and their
 * `nova verify --json` keys, the verdict, the server's booleans, digests
 * (the recorded capsule_id) and version or level tokens (PAE encoding,
 * trust levels, the dashboard build). Check names are fixed text. Every
 * value taken from the server passes an allowlist: a digest must look like
 * a digest, a token like a token, the manifest file like a bare file name;
 * anything else is `null`. Reasons, file names, signer subjects,
 * errors and every other free-text value are left out, so no capsule
 * content and no local path can travel with it. Commands use
 * `<capsule_dir>`, never this host's path, and the access token is never
 * an input.
 */
import type { CapsuleVerifyResult } from '../../../lib/api';
import { DASHBOARD_BUILD_VERSION } from '../../../lib/versionContract';
import {
  STATUS_WORDS,
  buildTrustChecks,
  trustVerdict,
  validateCommand,
  verifyCommands,
  type TrustStatus,
} from './checks';

export const EXPORT_FORMAT = 'novafabric.dashboard.verification-copy';
export const EXPORT_FORMAT_VERSION = 1;

export const EXPORT_NOTICE =
  'A copy of what the NovaFabric dashboard server reported when it verified this run, made in the browser. ' +
  'It is not an independent proof: to verify the capsule yourself, run the offline commands on your own copy ' +
  'of the capsule directory. A passed check states what the cryptography established about these files, ' +
  'not that their content is correct, compliant or certified.';

/** A sha256 digest as NovaSeal writes it (64 hex), optionally `sha256:`-prefixed. */
const DIGEST_RE = /^(?:sha256:)?[0-9a-f]{64}$/i;
/** A level, version or id token: letters, digits and `._:+-`, no spaces or slashes. */
const TOKEN_RE = /^[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}$/;
/** An RFC 3339 / ISO 8601 time as the verifier prints a timestamp's genTime. */
const TIME_RE = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:?\d{2})?$/;
/** A bare file name inside the capsule (`capsule.yaml`): no directory, no spaces. */
const FILENAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
/**
 * The one check whose display name embeds a server value (the manifest file):
 * exported under a fixed name, with the file in its own allowlisted field.
 */
const FIXED_NAMES: Record<string, string> = { 'manifest-binding': 'Manifest binding' };
/** Most tokens one list field carries. */
const MAX_TOKENS = 20;

const allow = (re: RegExp, value: unknown): string | null =>
  typeof value === 'string' && re.test(value) ? value : null;
const bool = (value: unknown): boolean | null => (typeof value === 'boolean' ? value : null);

export interface ExportedCheck {
  id: string;
  name: string;
  status: TrustStatus;
  status_words: string;
  /** Fixed text written by checks.ts. */
  method: string;
  limitation: string;
  nova_verify_json_fields: readonly string[];
  /** The offline command that re-checks it, or `null` with `no_cli_equivalent` saying why. */
  offline_command: string | null;
  no_cli_equivalent?: string;
  /** manifest-binding only: the manifest file the seal binds, when it is a bare file name. */
  manifest_file?: string | null;
}

export interface VerificationExport {
  format: typeof EXPORT_FORMAT;
  format_version: typeof EXPORT_FORMAT_VERSION;
  notice: string;
  exported_at: string;
  dashboard_version: string | null;
  run_id: string | null;
  source: {
    reported_by: 'dashboard server';
    /** true: the server used its host's novaseal.yaml; false: the capsule's own files only. */
    server_used_host_novaseal_config: boolean | null;
    sealed: boolean | null;
    valid: boolean | null;
    capture_incomplete: boolean;
  };
  verdict: { tone: string; headline: string };
  counts: Record<TrustStatus, number>;
  checks: ExportedCheck[];
  digests_and_versions: {
    /** As recorded in .seal/log-entry.json — established only when the capsule-id check passed. */
    capsule_id_as_recorded: string | null;
    capsule_id_check: TrustStatus | null;
    pae_encoding: string | null;
    signing_intent: string | null;
    signing_intent_status: string | null;
    identity_trust: string | null;
    timestamp_trust: string | null;
    timestamp_gen_time: string | null;
    log_inclusion: string | null;
    sealer_log: string | null;
    unanchored_claims: string[];
    redaction_proof_sha256: string | null;
  };
  /** `validate` only for a capture that stopped part way: it re-checks completeness. */
  offline_commands: { verify: string; strict: string; validate?: string };
}

/**
 * The export object. `now` and `dashboardVersion` are parameters so the tests
 * pin them; the capsule path is deliberately not one.
 */
export function verificationExport(
  runId: string,
  r: CapsuleVerifyResult,
  opts: { captureIncomplete?: boolean; now?: Date; dashboardVersion?: string } = {},
): VerificationExport {
  const captureIncomplete = opts.captureIncomplete ?? false;
  const checks = buildTrustChecks(r);
  const verdict = trustVerdict(r, checks, { captureIncomplete });
  const commands = verifyCommands();
  const count = (s: TrustStatus) => checks.filter(c => c.status === s).length;
  const capsuleIdCheck = checks.find(c => c.id === 'capsule-id');
  return {
    format: EXPORT_FORMAT,
    format_version: EXPORT_FORMAT_VERSION,
    notice: EXPORT_NOTICE,
    exported_at: (opts.now ?? new Date()).toISOString(),
    dashboard_version: allow(TOKEN_RE, opts.dashboardVersion ?? DASHBOARD_BUILD_VERSION),
    run_id: allow(TOKEN_RE, runId),
    source: {
      reported_by: 'dashboard server',
      server_used_host_novaseal_config: bool(r.configured),
      sealed: bool(r.sealed),
      valid: bool(r.valid),
      capture_incomplete: captureIncomplete,
    },
    // Fixed text and counts written by checks.ts, never a server string.
    verdict: { tone: verdict.tone, headline: verdict.headline },
    counts: {
      passed: count('passed'),
      failed: count('failed'),
      not_established: count('not_established'),
      not_applicable: count('not_applicable'),
    },
    checks: checks.map(c => ({
      id: c.id,
      // Fixed text only: the manifest file the server reported is not in a name.
      name: FIXED_NAMES[c.id] ?? c.name,
      status: c.status,
      status_words: STATUS_WORDS[c.status],
      method: c.method,
      limitation: c.limitation,
      nova_verify_json_fields: c.jsonFields,
      // buildTrustChecks(r) without a path: commands carry <capsule_dir>.
      offline_command: c.command,
      ...(c.command === null ? { no_cli_equivalent: c.noCommandReason } : {}),
      ...(c.id === 'manifest-binding' ? { manifest_file: allow(FILENAME_RE, r.manifest_file ?? 'capsule.yaml') } : {}),
    })),
    digests_and_versions: {
      capsule_id_as_recorded: allow(DIGEST_RE, r.capsule_id),
      capsule_id_check: capsuleIdCheck?.status ?? null,
      pae_encoding: allow(TOKEN_RE, r.pae_encoding),
      signing_intent: allow(TOKEN_RE, r.signing_intent),
      signing_intent_status: allow(TOKEN_RE, r.signing_intent_status),
      identity_trust: allow(TOKEN_RE, r.identity_trust),
      timestamp_trust: allow(TOKEN_RE, r.timestamp_trust),
      timestamp_gen_time: allow(TIME_RE, r.timestamp_gen_time),
      log_inclusion: allow(TOKEN_RE, r.log_inclusion),
      sealer_log: allow(TOKEN_RE, r.sealer_log),
      unanchored_claims: (r.unanchored_claims ?? [])
        .map(c => allow(TOKEN_RE, c))
        .filter((c): c is string => c !== null)
        .slice(0, MAX_TOKENS),
      redaction_proof_sha256: allow(DIGEST_RE, r.redaction_proof?.sha256),
    },
    offline_commands: {
      verify: commands.json,
      strict: commands.strict,
      ...(captureIncomplete ? { validate: validateCommand() } : {}),
    },
  };
}

/** The export as the text of a `.json` file. */
export function verificationExportJson(
  runId: string,
  r: CapsuleVerifyResult,
  opts: { captureIncomplete?: boolean; now?: Date; dashboardVersion?: string } = {},
): string {
  return `${JSON.stringify(verificationExport(runId, r, opts), null, 2)}\n`;
}
