/**
 * Trust Center — per-check model of one capsule verification (issue #271).
 *
 * Pure: turns the `POST /api/runs/{id}/verify` result into one row per check
 * `nova verify <capsule-dir>` performs, in the order its text report prints them.
 * The rules, which the unit tests pin:
 *
 * - A check reads **passed** only when the server reported that it ran and
 *   passed. A field the server did not send (older server, config error, an
 *   unsealed capsule) reads **not established**, never passed.
 * - **Not established** is also what a check that ran but rests on nothing the
 *   verifier trusts reads: a self-asserted signer, an unanchored timestamp, no
 *   sealer log, a seal made before `evidence_digests`.
 * - A check that compares files with the signed payload (manifest and evidence
 *   binding, capsule_id, capture record) never passes unless the signature
 *   verified: the payload is decoded without checking the signature.
 * - **Not applicable** is used only where the check has nothing to judge (no
 *   timestamp token, so no time to anchor).
 * - Nothing here claims factual correctness, compliance or certification: a
 *   check states what the cryptography established about these files.
 * - Every row also says how it was checked and what it does not show.
 */
import type { CapsuleVerifyResult } from '../../../lib/api';
import { novaCommand, pathWord, placeholder, type CommandOption } from '../../../lib/shell';

export type TrustStatus = 'passed' | 'failed' | 'not_established' | 'not_applicable';

export const STATUS_WORDS: Record<TrustStatus, string> = {
  passed: 'Passed',
  failed: 'Failed',
  not_established: 'Not established',
  not_applicable: 'Not applicable',
};

export interface TrustCheck {
  id: string;
  name: string;
  status: TrustStatus;
  /** Why the check has this status, in words. */
  reason: string;
  /** What the check looked at: capsule files, fields, anchors. */
  evidence: string[];
  /** How the verifier established it. */
  method: string;
  /** What this check, even passed, does not show. */
  limitation: string;
  /**
   * The exact `nova verify …` command an auditor runs offline to re-check this
   * check, or `null` when the CLI has no equivalent (`noCommandReason` says so:
   * a check is never given a generic command it does not answer).
   */
  command: string | null;
  /** Set only when `command` is `null`: why there is no command, in words. */
  noCommandReason?: string;
  /** Set when the row is open only because the seal does not cover a file, or does not say. */
  coverageGap?: boolean;
  /** The keys of that command's `--json` output that report this check. */
  jsonFields: readonly string[];
}

/** Placeholder used when the capsule path is not known. */
export const CAPSULE_PLACEHOLDER = '<capsule_dir>';

/**
 * Placeholder for an exported Evidence Bundle. Always a placeholder: the view does
 * not know where the auditor keeps the bundle, so no path (and no token) is put in it.
 */
export const BUNDLE_PLACEHOLDER = '<bundle>.zip';

const NOT_REPORTED = 'The server did not report this check, so it is not established here.';
const NOT_SEALED = 'The capsule has no .seal/ directory, so there is nothing to check.';
/** The states of a capsule with no seal, as the verify route answers them. */
export type MissingSeal =
  | 'never-sealed'
  | 'removed-on-purpose'
  | 'kept-seal-unexplained'
  | 'logged-and-gone'
  | 'cannot-tell'
  | 'record-unusable';

/**
 * What every screen says of each; only the first may read "Not sealed". The answers and the
 * words per screen are listed in tests/fixtures/dashboard/seal-states.json.
 */
export const MISSING_SEAL_WORDS: Record<MissingSeal, string> = {
  'never-sealed': 'Not sealed',
  'removed-on-purpose': 'Unsealed',
  'kept-seal-unexplained': 'A seal was removed and no record explains it',
  'logged-and-gone': 'A seal was logged for this run and is gone',
  'cannot-tell': 'Cannot tell whether this run was sealed',
  'record-unusable': 'Not checked: the unseal record cannot be used',
};

/** Which state a `sealed: false` answer is. */
export function missingSeal(r: CapsuleVerifyResult): MissingSeal {
  if (r.unseal_record_unusable) return 'record-unusable';
  if (r.inconsistent) return 'kept-seal-unexplained';
  if (r.unsealed) return 'removed-on-purpose';
  if (r.seal_logged_and_gone) return 'logged-and-gone';
  // Any other finding: whatever it is, "Not sealed" would be untrue.
  return r.tampered ? 'cannot-tell' : 'never-sealed';
}

/** The states where nothing is wrong or unknown: there is no `.seal/`, and that is all. */
const PLAIN_STATES: readonly MissingSeal[] = ['never-sealed', 'removed-on-purpose'];

/** The binding compares files with the envelope's payload, which only a verified signature makes "the signed" one. */
const UNSIGNED_PAYLOAD =
  'The files match the payload in the envelope, but the signature did not verify, so that payload is not shown to be the one that was signed.';

/**
 * The server's `log_integrity_ok` for a three-line summary: it is also false when
 * no proof and no log existed, and a check that never ran is not a failure.
 */
export function logInclusionOk(r: CapsuleVerifyResult): boolean | undefined | null {
  return r.log_inclusion === 'not-checked' ? null : r.log_integrity_ok;
}

/** The `nova verify` commands each check points to (flags as in `nova verify --help`). */
export function verifyCommands(capsulePath?: string | null) {
  const verify = (...options: CommandOption[]) =>
    novaCommand('nova verify', { args: [pathWord(capsulePath)], options, optionsFirst: true });
  const caBundle: CommandOption = ['--ca-bundle', placeholder('ca-bundle.pem')];
  const tsaBundle: CommandOption = ['--tsa-ca-bundle', placeholder('tsa-ca.pem')];
  return {
    json: verify('--json'),
    caBundle: verify('--json', caBundle),
    tsaBundle: verify('--json', tsaBundle),
    sealConfig: verify('--json', ['--seal-config', placeholder('sealer-novaseal.yaml')]),
    strict: verify('--strict', caBundle, tsaBundle),
  };
}

/**
 * The keys of `nova verify --json` that report each check — every one exists in
 * that output (src/novafabric/cli/verify.py, the `_emit_json` payload), which
 * tests/serve/test_run_verify_per_check_fields.py pins by reading this block.
 */
export const VERIFY_JSON_FIELDS: Record<string, readonly string[]> = {
  'signature': ['signature_ok', 'pae_encoding', 'signing_intent'],
  'timestamp-token': ['timestamp_ok', 'timestamp_present', 'timestamp_gen_time'],
  'timestamp-trust': ['timestamp_trust', 'tsa_chain_checked', 'tsa_chain_ok'],
  'log-inclusion': ['log_inclusion', 'log_integrity_ok', 'log_notes'],
  'sealer-log': ['sealer_log'],
  'manifest-binding': ['capsule_binding_ok', 'manifest_file', 'unsealed_manifests', 'unsealed_refs', 'binding_errors'],
  'evidence-binding': ['capsule_binding_ok', 'binding_errors', 'first_divergence'],
  'capsule-id': ['capsule_id_ok'],
  'signer-identity': ['identity_trust', 'signer_subject', 'ca_chain_checked', 'ca_chain_ok'],
  'capture-integrity': ['capture_tampered'],
  'special-entries': ['special_entries'],
  'redaction': ['not_covered_by_seal', 'binding_errors'],
  'recorded-inputs': ['not_covered_by_seal', 'binding_errors'],
};

type Check = Omit<TrustCheck, 'command' | 'jsonFields' | 'method' | 'limitation'>;

/** Completeness is re-checked by `nova validate`, not by a `nova verify --json` key. */
const COMPLETENESS_ID = 'capture-completeness';

/** How each check is made and what it does not show: fixed text, never a server value. */
const ABOUT: Record<string, Pick<TrustCheck, 'method' | 'limitation'>> = {
  'signature': {
    method: 'ECDSA P-256 verification of the DSSE envelope with the key of the certificate it carries.',
    limitation: 'Who holds the key (see Signer identity), or that the recorded content is true.',
  },
  'timestamp-token': {
    method: 'Parsing the RFC 3161 token and checking that it covers this envelope.',
    limitation: 'That the issuer is a trustworthy time authority (see Trusted time).',
  },
  'timestamp-trust': {
    method: 'Building the TSA certificate chain to the anchors the verifier was given.',
    limitation: 'When the run happened: a trusted time only says the seal existed by then.',
  },
  'log-inclusion': {
    method: 'Recomputing the Merkle inclusion proof the capsule carries, or finding its entry in a log.',
    limitation: 'That the log was never rewritten, or that anyone else witnessed its head.',
  },
  'sealer-log': {
    method: 'Looking up this capsule’s entry in the Merkle logs the verifier’s configuration names.',
    limitation: 'Anything independent of the sealer: it is the sealer’s own record.',
  },
  'manifest-binding': {
    method: 'Comparing the manifest file with the payload inside the signed envelope.',
    limitation: 'That what the manifest records really happened.',
  },
  'evidence-binding': {
    method: 'Hashing every file the seal lists and comparing it with the signed sha256.',
    limitation: 'Anything about a file added later: only listed files are covered.',
  },
  'capsule-id': {
    method: 'Comparing capsule_id in the log entry with the sha256 of the signed payload.',
    limitation: 'Anything about the run’s effects: it identifies the signed payload only.',
  },
  'signer-identity': {
    method: 'Building the signer certificate chain to a CA anchor the verifier was given.',
    limitation: 'That the named key holder recorded the run truthfully.',
  },
  'capture-integrity': {
    method: 'Reading the tampering record that capture wrote into the signed manifest.',
    limitation: 'Changes capture could not observe, or made before it started.',
  },
  'special-entries': {
    method: 'Listing every entry of the capsule directory without following links.',
    limitation: 'How the directory looked at any earlier time.',
  },
  'redaction': {
    method: 'Reading redaction-proof.json and checking it against the signed per-file digest.',
    limitation: 'That no secret or personal data remains: the scanner finds only what its rules match.',
  },
  'recorded-inputs': {
    method: 'Checking inputs/ and assets.jsonl against the signed per-file digests.',
    limitation: 'Where an input came from, who made it, or what the run read without recording it.',
  },
  [COMPLETENESS_ID]: {
    method: 'Reading the capture_incomplete marker of the manifest, and every line of the JSONL streams.',
    limitation: 'That every event of the run was captured.',
  },
};

function signature(r: CapsuleVerifyResult): Check {
  const base = {
    id: 'signature',
    name: 'Signature (DSSE ECDSA P-256)',
    evidence: [
      '.seal/manifest.dsse (the DSSE envelope)',
      ...(r.signer_subject ? [`embedded signer certificate: ${r.signer_subject} (a claim of the envelope)`] : []),
    ],
  };
  if (r.signature_ok === undefined) return { ...base, status: 'not_established', reason: NOT_REPORTED };
  if (r.signing_intent_status === 'mismatch') {
    return { ...base, status: 'failed', reason: 'The signing-intent label was edited after signing.' };
  }
  if (!r.signature_ok) {
    return {
      ...base,
      status: 'failed',
      reason: 'The signature does not verify over the signed manifest with the key the envelope names.',
    };
  }
  const notes: string[] = [];
  if (r.pae_encoding === 'legacy-le64') {
    notes.push('Signed over the pre-spec PAE (NovaFabric ≤ v0.102.x): stock DSSE tools will not verify it.');
  }
  if (r.signing_intent_status === 'label-only') {
    notes.push('The signing-intent label predates signed intents and is not authenticated.');
  }
  return {
    ...base,
    status: 'passed',
    reason: ['The signature verifies under the key in the envelope’s own certificate.', ...notes].join(' '),
  };
}

function timestampToken(r: CapsuleVerifyResult): Check {
  const base = {
    id: 'timestamp-token',
    name: 'Timestamp token (RFC 3161)',
    evidence: [
      '.seal/manifest.dsse.tsr',
      ...(r.timestamp_gen_time ? [`claimed time: ${r.timestamp_gen_time}`] : []),
    ],
  };
  if (r.timestamp_ok === undefined) return { ...base, status: 'not_established', reason: NOT_REPORTED };
  if (r.timestamp_ok === null || r.timestamp_trust === 'absent') {
    return {
      ...base,
      status: 'not_established',
      reason: 'No RFC 3161 token in the capsule: it claims no time. Timestamping is opt-in, so nova verify does not fail on this.',
    };
  }
  if (!r.timestamp_ok) {
    return { ...base, status: 'failed', reason: 'A token is present but is not intact or not bound to this envelope.' };
  }
  return {
    ...base,
    status: 'passed',
    reason: r.timestamp_strict === false
      ? 'The token is intact and bound to this envelope (only the legacy structural check could run).'
      : 'The token is intact and bound to this envelope.',
  };
}

function timestampTrust(r: CapsuleVerifyResult): Check {
  const base = {
    id: 'timestamp-trust',
    name: 'Trusted time (TSA trust anchor)',
    evidence: [
      ...(r.tsa_subject ? [`TSA certificate: ${r.tsa_subject}`] : []),
      r.tsa_chain_checked
        ? 'TSA trust anchors configured on the verifying host (tsa_ca_certs)'
        : 'no TSA trust anchor was supplied to the verifier',
    ],
  };
  if (r.tsa_chain_checked && r.tsa_chain_ok === false) {
    return {
      ...base,
      status: 'failed',
      reason: `The TSA certificate chain did not reach a trust anchor${r.tsa_chain_reason ? `: ${r.tsa_chain_reason}` : '.'}`,
    };
  }
  switch (r.timestamp_trust) {
    case 'anchored':
      return { ...base, status: 'passed', reason: 'The TSA chain reached a TSA trust anchor the verifier supplied: the time is trusted.' };
    case 'unanchored':
      return {
        ...base,
        status: 'not_established',
        reason: 'The token is intact, but no TSA trust anchor vouched for its issuer: the time is a claim, not trusted time.',
      };
    case 'absent':
      return { ...base, status: 'not_applicable', reason: 'No timestamp token, so there is no time to anchor.' };
    case 'invalid':
      return { ...base, status: 'failed', reason: 'The token failed its integrity check or its anchored chain check.' };
    default:
      return { ...base, status: 'not_established', reason: NOT_REPORTED };
  }
}

function logInclusion(r: CapsuleVerifyResult): Check {
  const base = {
    id: 'log-inclusion',
    name: 'Merkle log inclusion',
    evidence: ['.seal/log-entry.json (the inclusion proof the capsule carries)', ...(r.log_notes ?? [])],
  };
  switch (r.log_inclusion) {
    case 'local-log':
      return { ...base, status: 'passed', reason: 'The entry is in the sealer’s Merkle log available to the verifier.' };
    case 'carried-proof':
      return {
        ...base,
        status: 'passed',
        reason: 'The inclusion proof the capsule carries verifies. Its tree head is not signed or witnessed, so the log itself is not established (see Sealer’s Merkle log).',
      };
    case 'not-checked':
      return {
        ...base,
        status: 'not_established',
        reason: 'The capsule carries no inclusion proof and no available log holds its entry (sealed by NovaFabric ≤ v0.102.x).',
      };
    case 'failed':
      return { ...base, status: 'failed', reason: 'The log metadata is inconsistent with the capsule or with the log.' };
    default:
      return { ...base, status: 'not_established', reason: NOT_REPORTED };
  }
}

function sealerLog(r: CapsuleVerifyResult): Check {
  const base = {
    id: 'sealer-log',
    name: 'Sealer’s Merkle log',
    evidence: [r.configured ? 'the Merkle log(s) named in this host’s novaseal.yaml' : 'no novaseal.yaml on the verifying host, so no local log'],
  };
  switch (r.sealer_log) {
    case 'entry-found':
      return r.log_inclusion === 'failed'
        ? { ...base, status: 'failed', reason: 'The sealer’s log holds an entry for this capsule, but it does not match.' }
        : { ...base, status: 'passed', reason: 'The sealer’s log holds this capsule’s entry.' };
    case 'no-log':
      return { ...base, status: 'not_established', reason: 'No Merkle log was available to the verifier; inclusion rests on the capsule’s own proof.' };
    case 'not-sealer-log':
      return { ...base, status: 'not_established', reason: 'The available log holds no seals by this signer (another sealer’s log, or a new one).' };
    case 'unverifiable-other-version':
      return {
        ...base,
        status: 'not_established',
        reason: 'The signer’s log is available only under a newer root version; list the retired log in previous_merkle_dbs.',
      };
    case 'missing':
      return { ...base, status: 'failed', reason: 'The sealer’s log does not hold this capsule’s entry.' };
    case 'not-consulted':
      return { ...base, status: 'not_applicable', reason: 'Inclusion failed on the capsule’s own log metadata before any log was consulted.' };
    default:
      return { ...base, status: 'not_established', reason: NOT_REPORTED };
  }
}

function manifestBinding(r: CapsuleVerifyResult): Check {
  const file = r.manifest_file ?? 'capsule.yaml';
  const base = {
    id: 'manifest-binding',
    name: `Manifest binding (${file} matches the signed payload)`,
    evidence: [file, '.seal/manifest.dsse (signed payload)', ...(r.unsealed_manifests ?? []).map(m => `unsealed manifest: ${m}`), ...(r.unsealed_refs ?? []).map(m => `unsealed reference: ${m}`)],
  };
  if (r.manifest_present === undefined) return { ...base, status: 'not_established', reason: NOT_REPORTED };
  const unsealed = (r.unsealed_manifests?.length ?? 0) + (r.unsealed_refs?.length ?? 0);
  if (unsealed > 0) {
    return { ...base, status: 'failed', reason: 'A manifest or a signed reference that readers trust is not covered by the seal.' };
  }
  if (!r.manifest_present) {
    return { ...base, status: 'not_established', reason: 'No manifest file to compare with the signed payload.' };
  }
  if (!r.manifest_ok) {
    return { ...base, status: 'failed', reason: `${file} on disk disagrees with the signed payload.` };
  }
  if (!r.signature_ok) return { ...base, status: 'not_established', reason: UNSIGNED_PAYLOAD };
  return { ...base, status: 'passed', reason: `${file} on disk matches the signed payload.` };
}

function evidenceBinding(r: CapsuleVerifyResult): Check {
  const fileErrors = (r.binding_errors ?? []).filter(e => e.startsWith('evidence file'));
  const base = {
    id: 'evidence-binding',
    name: 'Evidence binding (per-file sha256)',
    evidence: ['evidence_digests in the signed payload', 'each evidence file in the capsule', ...fileErrors],
  };
  if (r.evidence_digests_present === undefined) return { ...base, status: 'not_established', reason: NOT_REPORTED };
  if (!r.evidence_digests_present) {
    return {
      ...base,
      status: 'not_established',
      reason: 'Sealed before evidence_digests: the seal signs the manifest only, so an edit to the evidence files would not be detected by the seal.',
    };
  }
  if (!r.evidence_digests_ok) {
    return { ...base, status: 'failed', reason: 'An evidence file was modified or removed after sealing.' };
  }
  if (!r.signature_ok) return { ...base, status: 'not_established', reason: UNSIGNED_PAYLOAD };
  return { ...base, status: 'passed', reason: 'Every evidence file the seal lists has the sha256 it signed.' };
}

function capsuleId(r: CapsuleVerifyResult): Check {
  const base = {
    id: 'capsule-id',
    name: 'Log-entry capsule_id matches the signed payload',
    evidence: ['.seal/log-entry.json capsule_id', ...(r.capsule_id ? [`capsule_id: ${r.capsule_id}`] : []), 'sha256 of the signed payload'],
  };
  if (r.capsule_id_ok === undefined) return { ...base, status: 'not_established', reason: NOT_REPORTED };
  if (!r.capsule_id_ok) {
    return { ...base, status: 'failed', reason: 'log-entry.json names a different capsule than the one that was signed.' };
  }
  if (!r.capsule_id || !r.signature_ok) {
    return { ...base, status: 'not_established', reason: 'There was no capsule_id or no verified signed payload to compare.' };
  }
  return { ...base, status: 'passed', reason: 'log-entry.json names the capsule that was signed.' };
}

function signerIdentity(r: CapsuleVerifyResult): Check {
  const base = {
    id: 'signer-identity',
    name: 'Signer identity (CA trust anchor)',
    evidence: [
      ...(r.signer_subject ? [`embedded signer certificate: ${r.signer_subject}`] : []),
      r.ca_chain_checked
        ? 'CA bundle configured on the verifying host (ca_bundle)'
        : 'no CA bundle was supplied to the verifier',
    ],
  };
  const statement = r.identity_statement ? ` (${r.identity_statement})` : '';
  if (r.ca_chain_checked && r.ca_chain_ok === false) {
    return {
      ...base,
      status: 'failed',
      reason: `The signer certificate chain did not reach an anchor in the CA bundle${r.ca_chain_reason ? `: ${r.ca_chain_reason}` : '.'}`,
    };
  }
  switch (r.identity_trust) {
    case 'ca-anchored':
      return { ...base, status: 'passed', reason: `The signer certificate chains to a CA anchor the verifier supplied${statement}.` };
    case 'local-ca-pinned':
      return {
        ...base,
        status: 'passed',
        reason: `The signer chains to the NovaFabric local seal CA the verifier supplied: continuity with that installation, not an external identity${statement}.`,
      };
    case 'self-asserted':
      return { ...base, status: 'not_established', reason: `Self-asserted: nothing the verifier trusts vouches for the signing key${statement}.` };
    case 'none':
      return { ...base, status: 'not_established', reason: 'No signature verified, so nothing about the signer is attested.' };
    default:
      return { ...base, status: 'not_established', reason: NOT_REPORTED };
  }
}

function captureIntegrity(r: CapsuleVerifyResult): Check {
  const base = {
    id: 'capture-integrity',
    name: 'Capture integrity (no workload tampering recorded)',
    evidence: ['metadata.capture_tampered in the signed manifest'],
  };
  if (r.capture_tampered === undefined) return { ...base, status: 'not_established', reason: NOT_REPORTED };
  if (r.capture_tampered !== null) {
    return { ...base, status: 'failed', reason: `The capture recorded tampering by the workload: ${r.capture_tampered}` };
  }
  if (!r.signature_ok) {
    return { ...base, status: 'not_established', reason: 'The signed manifest did not verify, so its record cannot be relied on.' };
  }
  return { ...base, status: 'passed', reason: 'The signed manifest records no tampering by the workload during capture.' };
}

function specialEntries(r: CapsuleVerifyResult): Check {
  const entries = r.special_entries ?? [];
  const base = {
    id: 'special-entries',
    name: 'No links or special files in the capsule',
    evidence: ['every entry in the capsule directory', ...entries.slice(0, 10), ...(entries.length > 10 ? [`… and ${entries.length - 10} more`] : [])],
  };
  if (r.special_entries === undefined) return { ...base, status: 'not_established', reason: NOT_REPORTED };
  if (entries.length > 0) {
    return { ...base, status: 'failed', reason: 'A symlink, FIFO, socket or device was planted in the capsule. NovaFabric never writes one.' };
  }
  return { ...base, status: 'passed', reason: 'No symlinks, FIFOs, sockets or devices in the capsule directory.' };
}

const PROOF_FILE = 'redaction-proof.json';
const BINDING_CHANGE_RE = /^evidence file (?:modified after sealing|missing): (.*)$/;

/** True when the verifier reported a matching file as modified or removed. */
function changed(r: CapsuleVerifyResult, match: (file: string) => boolean): boolean {
  return (r.binding_errors ?? []).some(e => {
    const found = BINDING_CHANGE_RE.exec(e);
    return found !== null && match(found[1]);
  });
}

const COVERAGE_NOT_REPORTED = 'The server did not report which files the seal covers.';

function redaction(r: CapsuleVerifyResult): Check {
  const p = r.redaction_proof;
  const base = {
    id: 'redaction',
    name: 'Redaction proof',
    evidence: [
      PROOF_FILE,
      'evidence_digests in the signed payload',
      ...(p?.sha256 ? [p.sha256] : []),
      ...(p && p.findings_total !== null ? [`findings recorded: ${p.findings_total}`] : []),
    ],
  };
  const open = (reason: string): Check => ({ ...base, status: 'not_established', reason });
  const gap = (reason: string): Check => ({ ...open(reason), coverageGap: true });
  if (p === undefined) return open(NOT_REPORTED);
  if (changed(r, f => f === PROOF_FILE)) {
    return { ...base, status: 'failed', reason: 'The redaction proof was modified or removed after sealing.' };
  }
  if (!p.present) return open('There is no redaction-proof.json: nothing shows the capsule was scanned for secrets.');
  if (!p.usable) return open('redaction-proof.json cannot be read as a redaction proof.');
  if (!Array.isArray(r.not_covered_by_seal)) {
    return r.evidence_digests_present === false
      ? open('The seal has no per-file digests, so nothing shows this is the proof written at capture.')
      : gap(COVERAGE_NOT_REPORTED);
  }
  if (r.unsealed_refs?.includes(PROOF_FILE)) return open('The seal does not cover this proof: it was added after sealing.');
  if (r.not_covered_by_seal.includes(PROOF_FILE)) return gap('The seal does not cover this proof: it was added after sealing.');
  if (!r.signature_ok) return open('The signature did not verify, so the signed digest is not established.');
  if (p.unsafe_skips) return open(`${p.unsafe_skips} finding(s) were marked to be left unredacted.`);
  return { ...base, status: 'passed', reason: 'The seal covers this redaction proof and it is unchanged.' };
}

const isInput = (file: string) => file === 'assets.jsonl' || file.startsWith('inputs/');

function recordedInputs(r: CapsuleVerifyResult): Check {
  const p = r.recorded_inputs;
  const added = (r.not_covered_by_seal ?? []).filter(isInput);
  const base = {
    id: 'recorded-inputs',
    name: 'Recorded inputs (input provenance)',
    evidence: ['inputs/', 'assets.jsonl', 'evidence_digests in the signed payload', ...added.slice(0, 10).map(f => `not covered: ${f}`)],
  };
  const open = (reason: string): Check => ({ ...base, status: 'not_established', reason });
  if (p === undefined) return open(NOT_REPORTED);
  if (changed(r, isInput)) {
    return { ...base, status: 'failed', reason: 'A recorded input was modified or removed after sealing.' };
  }
  if (r.unsealed_refs?.some(isInput)) return open('A recorded input was added after sealing: the seal does not cover it.');
  if (added.length > 0) {
    return { ...open(`${added.length} input file(s) are not covered by the seal.`), coverageGap: true };
  }
  if (p.input_files === 0 && p.asset_records === 0) {
    return { ...base, status: 'not_applicable', reason: 'The capsule records no input files and no assets.' };
  }
  if (p.asset_records === null) return open('assets.jsonl cannot be read.');
  if (!Array.isArray(r.not_covered_by_seal)) {
    return r.evidence_digests_present === false
      ? open('The seal has no per-file digests, so the inputs are not bound to it.')
      : { ...open(COVERAGE_NOT_REPORTED), coverageGap: true };
  }
  if (!r.signature_ok) return open('The signature did not verify, so the signed digests are not established.');
  return {
    ...base,
    status: 'passed',
    reason: `${p.input_files} input file(s) and ${p.asset_records} asset record(s), unchanged since sealing.`,
  };
}

function captureCompleteness(r: CapsuleVerifyResult): Check {
  const base = {
    id: COMPLETENESS_ID,
    name: 'Capture completeness',
    evidence: ['metadata.capture_incomplete in the manifest', 'the *.jsonl streams of the capsule'],
  };
  const open = (reason: string): Check => ({ ...base, status: 'not_established', reason });
  if (r.capture_incomplete === undefined) return open(NOT_REPORTED);
  if (r.capture_incomplete !== null) return open(`The capture did not finish: ${r.capture_incomplete}`);
  if (!r.signature_ok || !r.manifest_ok) return open('The signed manifest did not verify, so its record cannot be relied on.');
  // An older server does not send the count, so nobody looked at the lines.
  if (r.unreadable_lines == null) return open('Whether every line of the record can be read was not checked.');
  if (r.unreadable_lines > 0) {
    return open(`${r.unreadable_lines} line(s) of the record are not valid JSON objects and could not be read, so the record of this run is not complete.`);
  }
  return { ...base, status: 'passed', reason: 'Capture wrote its final manifest: no capture_incomplete marker is in it, and every line of the record is a valid JSON object.' };
}

/** Shown in place of a command for a check the CLI does not re-check. */
export const NO_CLI_EQUIVALENT =
  'No CLI equivalent: nova verify does not report this check, so there is no command that re-checks it independently.';

/**
 * Which `verifyCommands` entry re-checks each check. Total on purpose: a check
 * that is not listed here, or that has no `nova verify --json` key in
 * `VERIFY_JSON_FIELDS`, gets no command (`NO_CLI_EQUIVALENT`) rather than a
 * generic one that would not answer it. Checks that need an anchor point at the
 * flag that supplies it.
 */
export const CLI_PROOF: Record<string, keyof ReturnType<typeof verifyCommands>> = {
  'signature': 'json',
  'timestamp-token': 'json',
  'timestamp-trust': 'tsaBundle',
  'log-inclusion': 'json',
  'sealer-log': 'sealConfig',
  'manifest-binding': 'json',
  'evidence-binding': 'json',
  'capsule-id': 'json',
  'signer-identity': 'caBundle',
  'capture-integrity': 'json',
  'special-entries': 'json',
  'redaction': 'json',
  'recorded-inputs': 'json',
};

const own = (table: object, key: string) => Object.prototype.hasOwnProperty.call(table, key);

/** The offline command that re-checks one check, or why there is none. */
export function cliProofFor(id: string, capsulePath?: string | null): Pick<TrustCheck, 'command' | 'noCommandReason'> {
  if (id === COMPLETENESS_ID) return { command: validateCommand(capsulePath) };
  if (!own(CLI_PROOF, id) || !own(VERIFY_JSON_FIELDS, id) || VERIFY_JSON_FIELDS[id].length === 0) {
    return { command: null, noCommandReason: NO_CLI_EQUIVALENT };
  }
  return { command: verifyCommands(capsulePath)[CLI_PROOF[id]] };
}

/** `nova validate` re-checks a capture's completeness (`metadata.capture_incomplete`, #273). */
export function validateCommand(capsulePath?: string | null): string {
  return novaCommand('nova validate', { args: [pathWord(capsulePath)] });
}

/**
 * The offline check for an Evidence Bundle exported with `nova export-evidence`:
 * `nova verify <bundle>.zip` recomputes the artifact digests, `manifest_hash`, the
 * attestation signatures and the signed subjects. It takes no `--json` and no
 * `--strict`: `nova verify` refuses both on a `.zip` (exit 2); they are for
 * capsule directories. tests/serve/test_trust_center_commands_match_artifact_type.py
 * runs it on a real exported bundle.
 */
export function bundleVerifyCommand(): string {
  return novaCommand('nova verify', { args: [{ literal: BUNDLE_PLACEHOLDER }] });
}

/** Shown with `bundleVerifyCommand`: which artifact it is for, and why it has no --json. */
export const BUNDLE_COMMAND_NOTE =
  'For an Evidence Bundle you exported with nova export-evidence: run it on the .zip itself. ' +
  'The --json commands are for capsule directories; nova verify refuses --json on a .zip.';

/** Every check `nova verify <capsule-dir>` performs, with its own status. */
export function buildTrustChecks(r: CapsuleVerifyResult, capsulePath?: string | null): TrustCheck[] {
  const rows = [
    signature, timestampToken, timestampTrust, logInclusion, sealerLog,
    manifestBinding, evidenceBinding, capsuleId, signerIdentity, captureIntegrity, specialEntries,
    redaction, recordedInputs, captureCompleteness,
  ].map(fn => fn(r));
  return rows.map(row => {
    const state = missingSeal(r);
    const reason = PLAIN_STATES.includes(state) ? NOT_SEALED : `${MISSING_SEAL_WORDS[state]}.`;
    const sealed: Check = r.sealed === false ? { ...row, status: 'not_established', reason } : row;
    return { ...sealed, ...ABOUT[row.id], ...cliProofFor(row.id, capsulePath), jsonFields: own(VERIFY_JSON_FIELDS, row.id) ? VERIFY_JSON_FIELDS[row.id] : [] };
  });
}

export interface TrustVerdict {
  tone: 'passed' | 'failed' | 'partial' | 'neutral';
  headline: string;
  detail: string;
  /** Files the seal says nothing about, named; absent when every file is covered. */
  notCovered?: string;
}

/** One sentence over all checks — never stronger than the weakest check allows. */
/**
 * The verdict for a run whose capture stopped before its final manifest
 * (`metadata.capture_incomplete`, #273). It replaces any verdict but a failure:
 * a seal check can pass on the files that were written, and that must not read
 * as a verified capsule.
 */
export const CAPTURE_INCOMPLETE_VERDICT: TrustVerdict = {
  tone: 'partial',
  headline: 'Capture incomplete: this is not a verified capsule.',
  detail:
    'The capture stopped before it wrote the final manifest, so nova validate fails this capsule. ' +
    'The checks below cover only the files that were written; none of them makes the capture complete.',
};

export function trustVerdict(
  r: CapsuleVerifyResult,
  checks: TrustCheck[],
  opts: { captureIncomplete?: boolean } = {},
): TrustVerdict {
  const sealed = sealVerdict(r, checks);
  const incomplete = opts.captureIncomplete || Boolean(r.capture_incomplete);
  const verdict = incomplete && sealed.tone !== 'failed' ? CAPTURE_INCOMPLETE_VERDICT : sealed;
  // Absent (an older server) or null (not checked) is not "every file is covered".
  // A row open only for that reason says the same thing, so it does not replace it.
  const otherwisePassed = verdict.tone !== 'failed' && !incomplete && checks.every(
    c => c.status === 'passed' || c.status === 'not_applicable' || c.coverageGap === true,
  );
  if (r.sealed !== false && r.not_covered_by_seal == null && otherwisePassed) {
    return {
      tone: 'neutral',
      headline: 'No verdict: the server did not report which files the seal covers.',
      detail: 'Run nova verify on the capsule to see the files the seal does not cover.',
    };
  }
  const files = r.sealed === false ? [] : r.not_covered_by_seal ?? [];
  if (files.length === 0) return verdict;
  const count = `${files.length} ${files.length === 1 ? 'file is' : 'files are'} not covered by the seal`;
  const more = files.length > MAX_NAMED_FILES ? ` and ${files.length - MAX_NAMED_FILES} more` : '';
  const notCovered = `${count}: ${files.slice(0, MAX_NAMED_FILES).join(', ')}${more}.`;
  // `nova verify` exits 0 and no check fails, but the capsule was not all checked.
  // The headline carries the count only: it goes into the JSON copy, names do not.
  return otherwisePassed
    ? {
      tone: 'partial',
      headline: `Partially established: ${count}.`,
      detail: 'The sealed files are unchanged, so nova verify exits 0, and nova verify --strict fails. The seal says nothing about the files named here.',
      notCovered,
    }
    : { ...verdict, notCovered };
}

const MAX_NAMED_FILES = 10;

function sealVerdict(r: CapsuleVerifyResult, checks: TrustCheck[]): TrustVerdict {
  const count = (s: TrustStatus) => checks.filter(c => c.status === s).length;
  const failed = count('failed');
  const open = count('not_established');
  if (r.sealed === false) {
    const state = missingSeal(r);
    const words = MISSING_SEAL_WORDS[state];
    return {
      // A removed seal with no record is a finding, not merely the absence of a check.
      tone: r.tampered || r.inconsistent ? 'failed' : 'neutral',
      headline: PLAIN_STATES.includes(state) ? `${words}: nothing about this capsule is verified.` : `${words}.`,
      detail: r.message ?? NOT_SEALED,
    };
  }
  const statusOfRow = (id: string) => checks.find(c => c.id === id)?.status;
  // Said in the verdict itself: a good signature does not make the signer trusted.
  const signer = statusOfRow('signature') === 'passed' && statusOfRow('signer-identity') !== 'passed'
    ? 'the signature is valid, but the signer is not trusted; '
    : '';
  if (r.valid === false || failed > 0) {
    return {
      tone: 'failed',
      headline: failed > 0
        ? `Verification failed: ${signer}${failed} of ${checks.length} checks failed.`
        : 'Verification failed: nova verify rejects this capsule.',
      detail: 'nova verify exits 1 on this capsule. Each failed check says why; the errors the verifier reported are listed with the result.',
    };
  }
  if (r.valid === undefined) {
    return { tone: 'neutral', headline: 'No verdict: the server did not return one.', detail: NOT_REPORTED };
  }
  if (open > 0) {
    return {
      tone: 'partial',
      headline: `Partially established: ${signer}${open} of ${checks.length} checks are not established.`,
      detail: (r.unanchored_claims?.length ?? 0) > 0
        ? `nova verify exits 0, but these checks rest on nothing the verifier trusts or did not run. nova verify --strict fails on: ${r.unanchored_claims!.join(', ')}.`
        : 'nova verify exits 0, but these checks rest on nothing the verifier trusts or did not run.',
    };
  }
  return {
    tone: 'passed',
    headline: 'Every check passed.',
    detail: 'A passed check states what the cryptography established about these files, not that their content is correct or compliant.',
  };
}

/** Replaces every local path in `text` (here: absolute POSIX, `~/…`, `C:\…`, `file://…`). */
export const LOCAL_PATH = '<local path>';

/** `file:` URIs, wherever they appear (the `:` before `//` keeps them out of the path rule). */
const FILE_URI_RE = /\bfile:\/\/[^\s'"<>()[\],;]*/gi;
/** A quoted local path, as Python error messages print one: up to the closing quote, spaces included. */
const QUOTED_PATH_RE = /(['"])((?:~?\/|[A-Za-z]:\\)[^'"\n\r]*)\1/g;
/**
 * An unquoted local path. After the first token it absorbs each following
 * space-separated token that continues the path (contains `/`, or `\` for a
 * drive path), so `/home/a/my capsules/run 1/x.yaml` is redacted whole. Up to
 * three more words without a separator are captured as a candidate tail;
 * `pathTail` decides how many of them belong to a last component with a space.
 * A tail word must end at a space, quote, bracket, `=`, `,`, `;`, the end of
 * the text, or a `:` that is not followed by `/` or `\`. So it can never take
 * the start of the next path (`C` of `C:\…`, `~` of `~/…`), which then stays
 * free to be redacted on its own.
 */
const LOCAL_PATH_RE = new RegExp(
  String.raw`(^|[\s'"(\[=,;])(` +
    String.raw`~?\/[^\s'"()\[\],;:]+(?: +[^\s'"()\[\],;:/]*\/[^\s'"()\[\],;:]*)*` +
    String.raw`|[A-Za-z]:\\[^\s'"()\[\],;]+(?: +[^\s'"()\[\],;\\]*\\[^\s'"()\[\],;]*)*` +
    ')' +
    String.raw`((?: +[^\s'"()\[\]=,;:/\\]+(?=[\s'"()\[\]=,;]|:(?![\\/])|$)){0,3})`,
  'g',
);

/** A file extension that starts with a letter (`ca.pem`, `run 1.yaml`; not `v1.2`). */
const FILE_EXT_RE = /[A-Za-z0-9]\.[A-Za-z][A-Za-z0-9]{0,9}$/;
/** Words that start ordinary prose after a path; a tail never contains one. */
const PROSE_WORDS = new Set([
  'a', 'an', 'and', 'are', 'as', 'at', 'be', 'but', 'by', 'for', 'from', 'has', 'have', 'if', 'in',
  'into', 'is', 'it', 'no', 'not', 'of', 'on', 'or', 'the', 'then', 'to', 'was', 'were', 'with',
]);

/**
 * How much of `tail` (the words after an unquoted path, each with its leading
 * spaces) is the rest of a last path component that contains a space, as in
 * `/home/a/My Documents` or `C:\Users\a\run 1.yaml`. Paths in messages
 * carry no marker where they end, so this keeps to cases that read as a name:
 * - the path's own last component has no file extension (`x.yaml bad` ends at
 *   `x.yaml`), and no tail word is a common prose word (`at`, `is`, `the`, …);
 * - and either the last tail word has a file extension and the words before it
 *   start with a capital or a digit (`run 1.yaml`),
 * - or every tail word starts with a capital or a digit and the tail runs to
 *   the end of the text, a line break, `:`, `)`, `]`, a quote, `,`, `;` or a
 *   sentence-ending `.` (`run 1: unreadable`, `My Documents.`),
 * - or every tail word is a capitalised word (`My Documents expired`).
 * Lower-case words that follow a path (`/srv/capsules differ`) stay visible.
 */
function pathTail(path: string, tail: string, after: string): string {
  if (!tail) return '';
  const last = path.split(/[\\/]/).pop() ?? '';
  if (FILE_EXT_RE.test(last.replace(/\.+$/, ''))) return '';
  const tokens = tail.match(/ +[^ ]+/g) ?? [];
  const capOrDigit = (w: string) => /^[A-Z0-9]/.test(w);
  for (let n = tokens.length; n >= 1; n--) {
    const words = tokens.slice(0, n).map(t => t.trim());
    if (words.some(w => PROSE_WORDS.has(w.replace(/\.+$/, '').toLowerCase()))) continue;
    const lastWord = words[n - 1];
    const rest = tokens.slice(n).join('') + after;
    const kept = tokens.slice(0, n).join('');
    if (words.slice(0, -1).every(capOrDigit) && FILE_EXT_RE.test(lastWord.replace(/\.+$/, ''))) return kept;
    const ends = rest === ''
      || /^[\r\n:)\]'",;]/.test(rest)
      || (/\.$/.test(lastWord) && /^\s/.test(rest));
    if (ends && words.every(capOrDigit)) return kept;
    if (words.every(w => /^[A-Z][a-z]+$/.test(w.replace(/\.+$/, '')))) return kept;
  }
  return '';
}

/**
 * Removes local paths from text that leaves this host: `file://` URIs, quoted
 * paths (spaces included), and unquoted absolute (`/home/…`), home-relative
 * (`~/…`) or Windows drive paths that start at the beginning of the text or
 * after a space, quote, bracket, `=`, `,` or `;`. Capsule-relative names
 * (`.seal/manifest.dsse`, `outputs/x`), web URLs (`https://…`) and words such
 * as `signer/TSA` are kept — unless they directly continue a redacted path.
 */
export function redactLocalPaths(text: string): string {
  return text
    .replace(FILE_URI_RE, LOCAL_PATH)
    .replace(QUOTED_PATH_RE, (_m, quote: string) => `${quote}${LOCAL_PATH}${quote}`)
    // A sentence-ending full stop after a path stays in the text; tail words
    // that are not part of the path are put back as they were.
    .replace(LOCAL_PATH_RE, (m: string, lead: string, path: string, tail: string, offset: number, whole: string) => {
      const kept = pathTail(path, tail, whole.slice(offset + m.length));
      return `${lead}${LOCAL_PATH}${/\.+$/.exec(path + kept)?.[0] ?? ''}${tail.slice(kept.length)}`;
    });
}

/** Longest value, in characters, one summary field carries; longer ones are cut and say so. */
export const MAX_SUMMARY_VALUE = 300;
/** Most list items (errors, files a check looked at) one summary field carries. */
export const MAX_SUMMARY_ITEMS = 20;

/** C0 and C1 controls, DEL, Unicode line/paragraph separators and bidirectional controls. */
// eslint-disable-next-line no-control-regex
const UNSAFE_CHARS_RE = /[\u0000-\u001f\u007f-\u009f\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]/g;
const ESCAPES: Record<string, string> = { '\n': '\\n', '\r': '\\r', '\t': '\\t' };

/**
 * One untrusted value (an id, subject, file name, reason or error that came
 * from the capsule or the verifier) as a single safe line of text: local paths
 * redacted first, then every control, line-break and bidi character shown as a
 * visible escape (`\n`, `\r`, `\u001b`), then cut at `MAX_SUMMARY_VALUE`. A value
 * can therefore never start a new line in the summary, fake a verdict, or carry
 * terminal escape sequences into a ticket.
 */
export function summaryValue(value: unknown): string {
  const escaped = redactLocalPaths(String(value ?? '')).replace(
    UNSAFE_CHARS_RE,
    ch => ESCAPES[ch] ?? `\\u${ch.charCodeAt(0).toString(16).padStart(4, '0')}`,
  );
  return escaped.length > MAX_SUMMARY_VALUE
    ? `${escaped.slice(0, MAX_SUMMARY_VALUE)}… (${escaped.length - MAX_SUMMARY_VALUE} more characters cut)`
    : escaped;
}

function summaryList(values: readonly string[]): string[] {
  const shown = values.slice(0, MAX_SUMMARY_ITEMS).map(summaryValue);
  return values.length > MAX_SUMMARY_ITEMS ? [...shown, `… and ${values.length - MAX_SUMMARY_ITEMS} more`] : shown;
}

/** A file name for a downloaded summary or export: the run id, reduced to safe characters. */
export function summaryFilename(runId: string, extension: 'txt' | 'json' = 'txt'): string {
  const id = runId.replace(/[^A-Za-z0-9._-]+/g, '_').replace(/^[._]+/, '').slice(0, 80) || 'run';
  return `nova-verification-${id}.${extension}`;
}

/**
 * A plain-text summary a reviewer can paste into a ticket or attach to a report.
 *
 * Safe to share: it is built only from the run id and the verification result —
 * never the access token or any capture content — its commands use the
 * `<capsule_dir>` placeholder instead of this host's capsule path, and every
 * local path in a value is replaced with `<local path>`.
 *
 * Safe to read: the verdict is always the second line, written only from fixed
 * text and counts, before any value from the capsule. Every such value (run id,
 * capsule id, names, reasons, files, errors) passes `summaryValue`, so it stays
 * on its own line, shows control characters as escapes and is length-capped;
 * the capsule id is labelled as recorded. Each check keeps its status in words,
 * so a check that did not run reads "Not established", never "Passed".
 */
export function trustSummary(runId: string, r: CapsuleVerifyResult, captureIncomplete = false): string {
  const checks = buildTrustChecks(r);
  const verdict = trustVerdict(r, checks, { captureIncomplete });
  const commands = verifyCommands();
  const count = (s: TrustStatus) => checks.filter(c => c.status === s).length;
  const errors = r.errors ?? [];
  const lines = [
    'NovaFabric verification summary',
    `Verdict: ${verdict.headline}`,
    `Checks: ${count('passed')} passed, ${count('failed')} failed, ` +
      `${count('not_established')} not established, ${count('not_applicable')} not applicable.`,
    summaryValue(verdict.detail),
    ...(verdict.notCovered ? [summaryValue(verdict.notCovered)] : []),
    `Run: ${summaryValue(runId)}`,
    ...(r.capsule_id
      ? [`Capsule id (as recorded in .seal/log-entry.json, not verified; see the capsule_id check): ${summaryValue(r.capsule_id)}`]
      : []),
    r.configured
      ? 'Checked by the dashboard server with its host’s novaseal.yaml (its logs and trust anchors).'
      : 'Checked by the dashboard server from the capsule’s own files (no novaseal.yaml, local log or trust anchor).',
    `Values quoted from the capsule or the verifier are shown as recorded, one line each: control characters as escapes such as \\n, cut after ${MAX_SUMMARY_VALUE} characters.`,
    '',
    ...checks.flatMap((c, i) => [
      `${i + 1}. ${summaryValue(c.name)}: ${STATUS_WORDS[c.status]}`,
      `   Reason: ${summaryValue(c.reason)}`,
      `   Looked at: ${summaryList(c.evidence).join('; ')}`,
      `   How: ${c.method}`,
      `   Does not show: ${c.limitation}`,
      `   In nova verify --json: ${c.jsonFields.length > 0 ? c.jsonFields.join(', ') : 'none'}`,
      `   Check offline: ${c.command ?? c.noCommandReason ?? NO_CLI_EQUIVALENT}`,
    ]),
    ...(errors.length > 0
      ? ['', 'Errors the verifier reported (as recorded):', ...summaryList(errors).map(e => `- ${e}`)]
      : []),
    '',
    `Check it yourself, offline, on your own copy of the capsule directory: ${commands.json}`,
    `Require every claim to be anchored: ${commands.strict}`,
    `For an Evidence Bundle you exported with nova export-evidence (--json is for capsule directories): ${bundleVerifyCommand()}`,
    ...(captureIncomplete ? [`Check the capture is complete: ${validateCommand()}`] : []),
    'Replace each <…> with your own path or file. nova verify needs no server and no network.',
    'A passed check states what the cryptography established about these files, not that their content is correct, compliant or certified.',
  ];
  return redactLocalPaths(lines.join('\n'));
}
