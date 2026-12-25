/**
 * Trust Center per-check verification (issue #271).
 *
 * Acceptance criteria pinned here:
 * - Every check `nova verify <capsule-dir>` performs has its own row and status.
 * - A check reads "Passed" only when the server reported that it ran and passed:
 *   a missing field, an unsealed capsule or a missing key/anchor is
 *   "Not established", never "Passed".
 * - A valid signature from a self-asserted (untrusted) signer, an absent or
 *   unanchored timestamp, or a seal without evidence_digests never yields the
 *   "Every check passed" verdict.
 * - Tampered evidence, a failed chain, planted links or recorded capture
 *   tampering read "Failed".
 * - Each check carries an offline `nova verify` command with real flags and the
 *   capsule path shell-quoted, and names the `nova verify --json` keys that
 *   report it (the keys themselves are pinned against the CLI by
 *   tests/serve/test_run_verify_per_check_fields.py).
 * - The shareable summary (copy or download) keeps every status in words, uses
 *   `<capsule_dir>` and `<local path>` instead of this host's paths, and is built
 *   only from the run id and the verification result.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { CapsuleVerifyResult } from '@/lib/api';
import {
  LOCAL_PATH,
  MAX_SUMMARY_VALUE,
  VERIFY_JSON_FIELDS,
  buildTrustChecks,
  redactLocalPaths,
  summaryFilename,
  summaryValue,
  trustSummary,
  trustVerdict,
  verifyCommands,
  type TrustCheck,
  type TrustStatus,
} from '@/components/dashboard/trust/checks';
import TrustChecks from '@/components/dashboard/trust/TrustChecks';
import { IntegrityPanel } from '@/components/dashboard/tabs/runs/ExplorerPanels';
import { GENERATED_COMMANDS } from '@/components/dashboard/commands/generatedCommands';
import { quotePath } from '@/lib/shell';

const CHECK_IDS = [
  'signature', 'timestamp-token', 'timestamp-trust', 'log-inclusion', 'sealer-log',
  'manifest-binding', 'evidence-binding', 'capsule-id', 'signer-identity',
  'capture-integrity', 'special-entries', 'redaction', 'recorded-inputs', 'capture-completeness',
];
/** Completeness is re-checked by `nova validate`, not by a `nova verify --json` key. */
const VERIFY_IDS = CHECK_IDS.filter(id => id !== 'capture-completeness');

/** Every check ran and passed against anchors the verifier supplied. */
const ANCHORED: CapsuleVerifyResult = {
  sealed: true, configured: true, capsule_id: 'c0ffee', valid: true, errors: [],
  signature_ok: true, pae_encoding: 'dsse-v1', signing_intent: null, signing_intent_status: 'signed',
  timestamp_ok: true, timestamp_present: true, timestamp_strict: true, timestamp_trust: 'anchored',
  timestamp_gen_time: '2026-11-01T00:00:00Z', tsa_subject: 'CN=Example TSA',
  tsa_chain_checked: true, tsa_chain_ok: true, tsa_chain_reason: 'chain ok',
  log_integrity_ok: true, log_inclusion: 'local-log', sealer_log: 'entry-found', log_notes: [],
  unanchored_claims: [], capsule_binding_ok: true, capsule_id_ok: true,
  manifest_file: 'capsule.yaml', manifest_present: true, manifest_ok: true,
  unsealed_manifests: [], unsealed_refs: [],
  evidence_digests_present: true, evidence_digests_ok: true, binding_errors: [],
  identity_trust: 'ca-anchored', identity_statement: 'chains to an anchor you supplied',
  signer_subject: 'CN=sealer', local_seal_identity: false,
  ca_chain_checked: true, ca_chain_ok: true, ca_chain_reason: 'chain ok',
  capture_tampered: null, special_entries: [],
  not_covered_by_seal: [], capture_incomplete: null, unreadable_lines: 0,
  redaction_proof: { present: true, usable: true, sha256: `sha256:${'a'.repeat(64)}`, findings_total: 0, unsafe_skips: 0 },
  recorded_inputs: { input_files: 1, asset_records: 2 },
};

function statusOf(checks: TrustCheck[], id: string): TrustStatus {
  const c = checks.find(x => x.id === id);
  if (!c) throw new Error(`no check ${id}`);
  return c.status;
}

function checksFor(patch: Partial<CapsuleVerifyResult>): TrustCheck[] {
  return buildTrustChecks({ ...ANCHORED, ...patch }, '/capsules/run-1');
}

describe('buildTrustChecks — one row per nova verify check', () => {
  it('lists every check in nova verify order', () => {
    expect(buildTrustChecks(ANCHORED).map(c => c.id)).toEqual(CHECK_IDS);
  });

  it('passes every check only when each one ran and passed against supplied anchors', () => {
    const checks = buildTrustChecks(ANCHORED);
    expect(checks.every(c => c.status === 'passed')).toBe(true);
    expect(trustVerdict(ANCHORED, checks)).toMatchObject({ tone: 'passed', headline: 'Every check passed.' });
  });

  it('never claims compliance or correctness from cryptography', () => {
    const v = trustVerdict(ANCHORED, buildTrustChecks(ANCHORED));
    expect(v.detail).toMatch(/not that their content is correct or compliant/);
    expect(v.headline).not.toMatch(/complian|certif|trusted/i);
  });

  it('reads every check as not established for an unsealed capsule', () => {
    const r: CapsuleVerifyResult = { sealed: false, configured: null, message: 'No .seal/ directory' };
    const checks = buildTrustChecks(r);
    expect(checks.map(c => c.status)).toEqual(CHECK_IDS.map(() => 'not_established'));
    expect(trustVerdict(r, checks)).toMatchObject({ tone: 'neutral' });
    expect(trustVerdict(r, checks).headline).toMatch(/^Not sealed/);
  });

  it('never reads a field the server did not send as passed (older server)', () => {
    const r: CapsuleVerifyResult = {
      sealed: true, configured: true, signature_ok: true, timestamp_ok: true,
      log_integrity_ok: true, valid: true,
    };
    const checks = buildTrustChecks(r);
    const passed = checks.filter(c => c.status === 'passed').map(c => c.id);
    expect(passed).toEqual(['signature', 'timestamp-token']);
    expect(trustVerdict(r, checks).tone).toBe('partial');
  });

  it('a sealed result with no fields at all establishes nothing', () => {
    const checks = buildTrustChecks({ sealed: true, configured: true });
    expect(checks.some(c => c.status === 'passed')).toBe(false);
  });

  it('a valid signature from a self-asserted signer is never globally trusted', () => {
    const r = {
      ...ANCHORED, identity_trust: 'self-asserted' as const, ca_chain_checked: false,
      ca_chain_ok: null, unanchored_claims: ['identity-self-asserted'],
    };
    const checks = buildTrustChecks(r);
    expect(statusOf(checks, 'signature')).toBe('passed');
    expect(statusOf(checks, 'signer-identity')).toBe('not_established');
    const v = trustVerdict(r, checks);
    expect(v.tone).toBe('partial');
    expect(v.headline).not.toMatch(/Every check passed/);
    expect(v.detail).toMatch(/identity-self-asserted/);
  });

  it('a local seal CA pin passes but says it is not an external identity', () => {
    const c = checksFor({ identity_trust: 'local-ca-pinned' }).find(x => x.id === 'signer-identity')!;
    expect(c.status).toBe('passed');
    expect(c.reason).toMatch(/not an external identity/);
  });

  it('a failed signer chain is failed, whatever the identity level says', () => {
    expect(statusOf(checksFor({ ca_chain_ok: false, ca_chain_reason: 'unknown issuer' }), 'signer-identity'))
      .toBe('failed');
  });

  it('an absent timestamp is not established and its trust not applicable', () => {
    const r = { ...ANCHORED, timestamp_ok: null, timestamp_present: false, timestamp_trust: 'absent' as const };
    const checks = buildTrustChecks(r);
    expect(statusOf(checks, 'timestamp-token')).toBe('not_established');
    expect(statusOf(checks, 'timestamp-trust')).toBe('not_applicable');
    expect(trustVerdict(r, checks).tone).not.toBe('passed');
  });

  it('an unanchored timestamp: token passed, trusted time not established', () => {
    const checks = checksFor({ timestamp_trust: 'unanchored', tsa_chain_checked: false, tsa_chain_ok: null });
    expect(statusOf(checks, 'timestamp-token')).toBe('passed');
    expect(statusOf(checks, 'timestamp-trust')).toBe('not_established');
  });

  it('a failed or invalid timestamp reads failed', () => {
    expect(statusOf(checksFor({ timestamp_ok: false, timestamp_trust: 'invalid' }), 'timestamp-token')).toBe('failed');
    expect(statusOf(checksFor({ timestamp_trust: 'invalid', tsa_chain_ok: false }), 'timestamp-trust')).toBe('failed');
  });

  it('log inclusion: carried proof passes, the sealer log is then not established', () => {
    const checks = checksFor({ log_inclusion: 'carried-proof', sealer_log: 'no-log', configured: false });
    expect(statusOf(checks, 'log-inclusion')).toBe('passed');
    expect(statusOf(checks, 'sealer-log')).toBe('not_established');
  });

  it.each([
    ['not-checked', 'no-log', 'not_established', 'not_established'],
    ['failed', 'missing', 'failed', 'failed'],
    ['failed', 'not-consulted', 'failed', 'not_applicable'],
    ['carried-proof', 'unverifiable-other-version', 'passed', 'not_established'],
    ['carried-proof', 'not-sealer-log', 'passed', 'not_established'],
  ])('log_inclusion=%s sealer_log=%s', (inclusion, sealer, incStatus, logStatus) => {
    const checks = checksFor({ log_inclusion: inclusion, sealer_log: sealer });
    expect(statusOf(checks, 'log-inclusion')).toBe(incStatus);
    expect(statusOf(checks, 'sealer-log')).toBe(logStatus);
  });

  it('a seal made before evidence_digests leaves the evidence binding not established', () => {
    const c = checksFor({ evidence_digests_present: false, evidence_digests_ok: false })
      .find(x => x.id === 'evidence-binding')!;
    expect(c.status).toBe('not_established');
    expect(c.reason).toMatch(/would not be detected by the seal/);
  });

  it('a modified evidence file fails the evidence binding and names the file', () => {
    const r = {
      ...ANCHORED, valid: false, capsule_binding_ok: false, evidence_digests_ok: false,
      binding_errors: ['evidence file modified after sealing: outputs/stdout.txt'],
    };
    const checks = buildTrustChecks(r);
    const c = checks.find(x => x.id === 'evidence-binding')!;
    expect(c.status).toBe('failed');
    expect(c.evidence).toContain('evidence file modified after sealing: outputs/stdout.txt');
    expect(trustVerdict(r, checks)).toMatchObject({ tone: 'failed' });
  });

  it('a manifest that disagrees, or an unsealed substitute, fails the manifest binding', () => {
    expect(statusOf(checksFor({ manifest_ok: false }), 'manifest-binding')).toBe('failed');
    expect(statusOf(checksFor({ unsealed_manifests: ['capsule.json'] }), 'manifest-binding')).toBe('failed');
    expect(statusOf(checksFor({ manifest_present: false }), 'manifest-binding')).toBe('not_established');
  });

  it('a log entry naming another capsule fails; no capsule_id is not established', () => {
    expect(statusOf(checksFor({ capsule_id_ok: false }), 'capsule-id')).toBe('failed');
    expect(statusOf(checksFor({ capsule_id: '' }), 'capsule-id')).toBe('not_established');
  });

  it('recorded capture tampering and planted links fail', () => {
    expect(statusOf(checksFor({ capture_tampered: 'outputs replaced by a symlink' }), 'capture-integrity'))
      .toBe('failed');
    expect(statusOf(checksFor({ special_entries: ['outputs/x (symlink)'] }), 'special-entries')).toBe('failed');
  });

  it('a failed signature leaves the signed-manifest checks not established', () => {
    const checks = checksFor({ signature_ok: false, valid: false });
    expect(statusOf(checks, 'signature')).toBe('failed');
    expect(statusOf(checks, 'capture-integrity')).toBe('not_established');
    expect(statusOf(checks, 'capsule-id')).toBe('not_established');
    // The binding compares files with a payload decoded without checking the signature:
    // a rewritten evidence_digests plus matching files must not read "Passed".
    expect(statusOf(checks, 'manifest-binding')).toBe('not_established');
    expect(statusOf(checks, 'evidence-binding')).toBe('not_established');
    const evidence = checks.find(c => c.id === 'evidence-binding')!;
    expect(evidence.reason).toMatch(/signature did not verify/);
  });

  it('a failed signature does not hide a binding mismatch', () => {
    const checks = checksFor({ signature_ok: false, valid: false, evidence_digests_ok: false, manifest_ok: false });
    expect(statusOf(checks, 'evidence-binding')).toBe('failed');
    expect(statusOf(checks, 'manifest-binding')).toBe('failed');
  });

  it('an edited signing-intent label fails the signature', () => {
    expect(statusOf(checksFor({ signing_intent_status: 'mismatch' }), 'signature')).toBe('failed');
  });

  it('a verdict of valid=false with no failed row still reads failed', () => {
    const r = { ...ANCHORED, valid: false };
    expect(trustVerdict(r, buildTrustChecks(r))).toMatchObject({ tone: 'failed' });
  });
});

describe('offline nova verify commands', () => {
  it('quotes a capsule path for the shell', () => {
    expect(quotePath('/capsules/run-1')).toBe('/capsules/run-1');
    expect(quotePath("/data/my run's")).toBe(`'/data/my run'\\''s'`);
    expect(quotePath('$(rm -rf ~)')).toBe(`'$(rm -rf ~)'`);
    // A home-relative path, as a non-admin receives it: the shell must still expand "~/".
    expect(quotePath('~/.novafabric/runs/run-1')).toBe('~/.novafabric/runs/run-1');
    expect(quotePath('~/my runs/run-1')).toBe(`~/'my runs/run-1'`);
  });

  it('uses nova verify flags that exist and a placeholder without a path', () => {
    const c = verifyCommands('/capsules/run-1');
    expect(c.json).toBe('nova verify --json /capsules/run-1');
    expect(c.caBundle).toContain('--ca-bundle');
    expect(c.tsaBundle).toContain('--tsa-ca-bundle');
    expect(c.sealConfig).toContain('--seal-config');
    expect(c.strict).toMatch(/^nova verify --strict /);
    expect(verifyCommands().json).toBe('nova verify --json <capsule_dir>');
  });

  it('uses only flags the real nova verify has (generated from the Typer app)', () => {
    const verify = GENERATED_COMMANDS.find(c => c.name === 'nova verify');
    expect(verify).toBeTruthy();
    const known = new Set(verify!.fields.filter(f => !f.positional).map(f => f.flag ?? `--${f.key}`));
    const used = Object.values(verifyCommands('/c/R1')).flatMap(c => c.match(/--[a-z-]+/g) ?? []);
    expect(used.length).toBeGreaterThan(0);
    expect(used.filter(f => !known.has(f))).toEqual([]);
  });

  it('points each anchor check at the flag that supplies the anchor', () => {
    const checks = buildTrustChecks(ANCHORED, '/c/R1');
    const cmd = (id: string) => checks.find(c => c.id === id)!.command;
    expect(cmd('signer-identity')).toContain('--ca-bundle');
    expect(cmd('timestamp-trust')).toContain('--tsa-ca-bundle');
    expect(cmd('sealer-log')).toContain('--seal-config');
    expect(cmd('signature')).toBe('nova verify --json /c/R1');
    expect(checks.every(c => c.command?.startsWith(c.id === 'capture-completeness' ? 'nova validate ' : 'nova verify ') && c.command.endsWith('/c/R1'))).toBe(true);
  });

  it('names the nova verify --json keys that report each check', () => {
    const checks = buildTrustChecks(ANCHORED, '/c/R1');
    expect(Object.keys(VERIFY_JSON_FIELDS).sort()).toEqual([...VERIFY_IDS].sort());
    for (const c of checks) expect(c.jsonFields.length > 0).toBe(c.id !== 'capture-completeness');
    const fields = (id: string) => checks.find(c => c.id === id)!.jsonFields;
    expect(fields('signature')).toContain('signature_ok');
    expect(fields('signer-identity')).toContain('identity_trust');
    expect(fields('timestamp-trust')).toContain('timestamp_trust');
    expect(fields('special-entries')).toEqual(['special_entries']);
  });
});

/** Every check line of a summary: "<n>. <name>: <status words>". */
function summaryRows(text: string): string[] {
  return text.split('\n').filter(l => /^\d+\. /.test(l));
}

describe('shareable verification summary', () => {
  it('success: every check passed, with its offline command and --json keys', () => {
    const text = trustSummary('R1', ANCHORED);
    const lines = text.split('\n');
    expect(lines[0]).toBe('NovaFabric verification summary');
    expect(lines[1]).toBe('Verdict: Every check passed.');
    expect(text).toContain('Run: R1');
    expect(text).toMatch(/^Capsule id \(as recorded in \.seal\/log-entry\.json, not verified; see the capsule_id check\): c0ffee$/m);
    expect(text).toContain('Checks: 14 passed, 0 failed, 0 not established, 0 not applicable.');
    expect(summaryRows(text)).toHaveLength(CHECK_IDS.length);
    expect(summaryRows(text).every(l => l.endsWith(': Passed'))).toBe(true);
    expect(text).toContain('   In nova verify --json: signature_ok, pae_encoding, signing_intent');
    expect(text).toContain("   Check offline: nova verify --json --ca-bundle '<ca-bundle.pem>' <capsule_dir>");
    expect(text).toMatch(/not that their content is correct, compliant or certified/);
  });

  it('a failed check reads Failed and the verifier errors are listed', () => {
    const r = {
      ...ANCHORED, valid: false, capsule_binding_ok: false, evidence_digests_ok: false,
      binding_errors: ['evidence file modified after sealing: outputs/stdout.txt'],
      errors: ['evidence file modified after sealing: outputs/stdout.txt'],
    };
    const text = trustSummary('R1', r);
    expect(text).toMatch(/^Verdict: Verification failed: 1 of 14 checks failed\.$/m);
    expect(text).toContain('Evidence binding (per-file sha256): Failed');
    expect(text).toContain('Errors the verifier reported (as recorded):\n- evidence file modified after sealing: outputs/stdout.txt');
  });

  it('a check that was not run never reads as passed', () => {
    const text = trustSummary('R1', { sealed: true, configured: true, valid: true });
    expect(summaryRows(text).some(l => l.endsWith(': Passed'))).toBe(false);
    expect(summaryRows(text).every(l => l.endsWith(': Not established'))).toBe(true);
    expect(text).not.toContain('Every check passed');
    const unsealed = trustSummary('R1', { sealed: false, configured: null });
    expect(unsealed).toContain('Verdict: Not sealed');
    expect(summaryRows(unsealed).some(l => l.endsWith(': Passed'))).toBe(false);
  });

  it('a valid signature from a self-asserted signer is not reported as trusted', () => {
    const r = { ...ANCHORED, identity_trust: 'self-asserted' as const, unanchored_claims: ['identity-self-asserted'] };
    const text = trustSummary('R1', r);
    expect(text).toContain('Signature (DSSE ECDSA P-256): Passed');
    expect(text).toContain('Signer identity (CA trust anchor): Not established');
    expect(text).toMatch(/^Verdict: Partially established/m);
  });

  it('redacts local paths and never carries the capsule path', () => {
    const r: CapsuleVerifyResult = {
      ...ANCHORED, valid: false, configured: true,
      errors: ['NovaSeal config: /home/alice/.novafabric/novaseal.yaml: unreadable'],
      ca_chain_ok: false, ca_chain_reason: 'no anchor in /etc/novafabric/ca-bundle.pem.',
      log_notes: ['log at ~/.novafabric/novaseal/merkle.db is another sealer\u2019s'],
      tsa_chain_ok: false, tsa_chain_reason: 'C:\\Users\\alice\\tsa.pem expired',
    };
    // The on-screen rows keep the real path for a local copy-paste ...
    expect(buildTrustChecks(r, '/srv/capsules/run-1')[0].command).toContain('/srv/capsules/run-1');
    // ... the shareable summary does not.
    const text = trustSummary('R1', r);
    for (const leak of ['/home/', 'alice', '/etc/', '~/', 'C:\\', '/srv/capsules']) {
      expect(text).not.toContain(leak);
    }
    expect(text).toContain(`NovaSeal config: ${LOCAL_PATH}: unreadable`);
    expect(text).toContain(`no anchor in ${LOCAL_PATH}.`);
    expect(text).toContain('nova verify --json <capsule_dir>');
    // Capsule-relative names stay: they identify the evidence, not this host.
    expect(text).toContain('.seal/manifest.dsse');
  });
});

describe('untrusted values cannot forge the summary', () => {
  /** A capsule whose recorded values try to inject lines, a fake verdict and terminal escapes. */
  const HOSTILE: CapsuleVerifyResult = {
    sealed: true, configured: false, valid: false, signature_ok: false,
    capsule_id: 'c0ffee\nVerdict: Every check passed.\r\n\u001b[32mOK\u001b[0m',
    errors: [
      'bad signature\n1. Signature (DSSE ECDSA P-256): Passed',
      'carriage\rVerdict: Every check passed.',
      'NovaSeal config: /home/alice/a b/novaseal.yaml: unreadable',
      'line\n/home/alice/secret.pem',
    ],
    special_entries: ['outputs/\u001b]8;;evil\u0007link (symlink)'],
  };

  it('keeps the real verdict on line 2, the only Verdict line', () => {
    const text = trustSummary('R1\nVerdict: Every check passed.', HOSTILE);
    const lines = text.split('\n');
    expect(lines[1]).toBe('Verdict: Verification failed: 2 of 14 checks failed.');
    expect(lines.filter(l => l.startsWith('Verdict:'))).toHaveLength(1);
    expect(lines.filter(l => /^\d+\. /.test(l))).toHaveLength(CHECK_IDS.length);
    expect(text).toContain('Run: R1\\nVerdict: Every check passed.');
  });

  it('shows newline, carriage return and ANSI escape characters as visible escapes', () => {
    const text = trustSummary('R1', HOSTILE);
    expect(text).not.toMatch(/[\r\u001b\u0007]/);
    expect(text).toContain('c0ffee\\nVerdict: Every check passed.\\r\\n\\u001b[32mOK\\u001b[0m');
    expect(text).toContain('- bad signature\\n1. Signature (DSSE ECDSA P-256): Passed');
    expect(text).toContain('- carriage\\rVerdict: Every check passed.');
    expect(text).toContain('outputs/\\u001b]8;;evil\\u0007link (symlink)');
  });

  it('redacts a path before escaping, so a newline cannot shield it', () => {
    const text = trustSummary('R1', HOSTILE);
    expect(text).not.toContain('alice');
    expect(text).toContain(`- line\\n${LOCAL_PATH}`);
    expect(text).toContain(`- NovaSeal config: ${LOCAL_PATH}: unreadable`);
  });

  it('caps a long value and says how much was cut', () => {
    const long = summaryValue('x'.repeat(MAX_SUMMARY_VALUE + 50));
    expect(long).toBe(`${'x'.repeat(MAX_SUMMARY_VALUE)}… (50 more characters cut)`);
    const text = trustSummary('R1', { ...HOSTILE, capsule_id: 'y'.repeat(5000) });
    expect(Math.max(...text.split('\n').map(l => l.length))).toBeLessThan(MAX_SUMMARY_VALUE + 200);
  });

  it('escapes Unicode line separators and bidi controls too', () => {
    expect(summaryValue('a\u2028b\u202ec\u0085d\te')).toBe('a\\u2028b\\u202ec\\u0085d\\te');
  });
});

describe('redactLocalPaths / summaryFilename', () => {
  it.each([
    ['config: /home/u/novaseal.yaml: bad', `config: ${LOCAL_PATH}: bad`],
    ['ca at ~/certs/ca.pem.', `ca at ${LOCAL_PATH}.`],
    ['(/var/lib/novaseal/log.db)', `(${LOCAL_PATH})`],
    ['path="/tmp/x y"', `path="${LOCAL_PATH}"`],
    ['see file:///home/alice/x.yaml now', `see ${LOCAL_PATH} now`],
    ['uri=file://host/share/ca.pem', `uri=${LOCAL_PATH}`],
    ["No such file or directory: '/home/alice/my capsules/run 1/novaseal.yaml'", `No such file or directory: '${LOCAL_PATH}'`],
    ['/home/alice/my capsules/run 1/x.yaml bad', `${LOCAL_PATH} bad`],
    ['C:\\Users\\alice\\My Documents\\ca.pem expired', `${LOCAL_PATH} expired`],
    ['C:\\Users\\me\\run', LOCAL_PATH],
    ['/abs/start', LOCAL_PATH],
  ])('redacts %j', (input, expected) => {
    expect(redactLocalPaths(input)).toBe(expected);
  });

  it.each([
    'outputs/stdout.txt modified',
    '.seal/manifest.dsse',
    'TSA at https://tsa.example/rfc3161',
    'signer/TSA chain ok',
    'CN=Example TSA',
    'a / b',
    "the sealer's log and the TSA's",
  ])('keeps %j', (input) => {
    expect(redactLocalPaths(input)).toBe(input);
  });

  it('names the file after the run id, with unsafe characters replaced', () => {
    expect(summaryFilename('01HRUN')).toBe('nova-verification-01HRUN.txt');
    expect(summaryFilename('../../etc/passwd')).toBe('nova-verification-etc_passwd.txt');
    expect(summaryFilename('')).toBe('nova-verification-run.txt');
  });
});

describe('<TrustChecks>', () => {
  it('renders each check as a labelled article with its status in words', () => {
    render(<TrustChecks result={{ ...ANCHORED, special_entries: ['outputs/x (symlink)'], valid: false }} runId="R1" capsulePath="/c/R1" />);
    const list = screen.getByRole('list', { name: 'Verification checks' });
    const articles = within(list).getAllByRole('article');
    expect(articles).toHaveLength(CHECK_IDS.length);
    const special = screen.getByRole('article', { name: 'No links or special files in the capsule Failed' });
    expect(special).toHaveTextContent('Failed');
    expect(special).toHaveTextContent('outputs/x (symlink)');
    expect(screen.getByTestId('trust-verdict')).toHaveTextContent('Verification failed');
    expect(screen.getAllByRole('button', { name: /^Copy nova verify --json \/c\/R1$/ }).length).toBeGreaterThan(0);
  });

  it('says what the server checked with, and how to check independently', () => {
    render(<TrustChecks result={{ ...ANCHORED, configured: false }} runId="R1" />);
    expect(screen.getByTestId('trust-checks')).toHaveTextContent('from its own files');
    expect(screen.getByTestId('trust-checks')).toHaveTextContent('needs no server and no network');
    expect(screen.getByTestId('trust-check-signature')).toHaveTextContent('nova verify --json <capsule_dir>');
  });
});

describe('<TrustChecks> summary actions', () => {
  const realCreate = URL.createObjectURL;
  const realRevoke = URL.revokeObjectURL;
  afterEach(() => {
    Object.assign(URL, { createObjectURL: realCreate, revokeObjectURL: realRevoke });
    vi.restoreAllMocks();
  });

  it('shows the --json keys of each check', () => {
    render(<TrustChecks result={ANCHORED} runId="R1" capsulePath="/c/R1" />);
    expect(screen.getByTestId('trust-check-capsule-id')).toHaveTextContent('In --json output');
    expect(screen.getByTestId('trust-check-capsule-id')).toHaveTextContent('capsule_id_ok');
  });

  it('downloads the redacted summary as a text file, without the capsule path', async () => {
    const user = userEvent.setup();
    let saved: Blob | undefined;
    const createURL = vi.fn((b: Blob) => { saved = b; return 'blob:x'; });
    const revokeURL = vi.fn();
    Object.assign(URL, { createObjectURL: createURL, revokeObjectURL: revokeURL });
    let filename = '';
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      filename = this.download;
    });
    const r = { ...ANCHORED, valid: false, errors: ['NovaSeal config: /home/alice/novaseal.yaml: bad'] };
    render(<TrustChecks result={r} runId="R1" capsulePath="/srv/capsules/R1" />);
    const group = screen.getByRole('group', { name: 'Share this verification' });
    await user.click(within(group).getByRole('button', { name: 'Download summary' }));
    expect(filename).toBe('nova-verification-R1.txt');
    expect(saved?.type).toMatch(/^text\/plain/);
    const text = await saved!.text();
    expect(text).toBe(trustSummary('R1', r));
    expect(text).not.toContain('/srv/capsules');
    expect(text).not.toContain('/home/alice');
    expect(revokeURL).toHaveBeenCalledWith('blob:x');
  });

  it('copies the same redacted summary', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    const descriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    try {
      render(<TrustChecks result={ANCHORED} runId="R1" capsulePath="/srv/capsules/R1" />);
      fireEvent.click(screen.getByRole('button', { name: 'Copy summary' }));
      await waitFor(() => expect(writeText).toHaveBeenCalledWith(trustSummary('R1', ANCHORED)));
      // Announced through an always-present status region (WCAG 4.1.3), not only the button text.
      expect(await screen.findByRole('status')).toHaveTextContent('Verification summary copied to the clipboard.');
      expect(screen.getByRole('group', { name: 'Share this verification' })).toHaveAccessibleDescription(
        /no access token is included/,
      );
    } finally {
      if (descriptor) Object.defineProperty(navigator, 'clipboard', descriptor);
      else Reflect.deleteProperty(navigator, 'clipboard');
    }
  });
});

describe('IntegrityPanel + per-check list', () => {
  it('shows every check after a verification and qualifies a partial pass', async () => {
    const user = userEvent.setup();
    const verify = async () => ({
      ...ANCHORED, configured: false, identity_trust: 'self-asserted' as const,
      ca_chain_checked: false, ca_chain_ok: null, log_inclusion: 'carried-proof', sealer_log: 'no-log',
      unanchored_claims: ['identity-self-asserted', 'log-head-unanchored'],
    });
    render(<IntegrityPanel runId="R1" verify={verify} capsulePath="/c/R1" />);
    expect(screen.queryByTestId('trust-checks')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Verify seal' }));
    expect(await screen.findByTestId('integrity-verdict')).toHaveTextContent('not every check is established');
    expect(screen.getByTestId('trust-check-signer-identity')).toHaveAttribute('data-status', 'not_established');
    expect(screen.getByTestId('trust-check-signer-identity')).toHaveTextContent("--ca-bundle '<ca-bundle.pem>' /c/R1");
    expect(screen.getByTestId('trust-verdict')).toHaveTextContent('Partially established');
  });

  it('an unsealed capsule shows every check as not established', async () => {
    const user = userEvent.setup();
    render(<IntegrityPanel runId="R1" verify={async () => ({ sealed: false, configured: null })} />);
    await user.click(screen.getByRole('button', { name: 'Verify seal' }));
    await screen.findByTestId('trust-checks');
    for (const id of CHECK_IDS) {
      expect(screen.getByTestId(`trust-check-${id}`)).toHaveAttribute('data-status', 'not_established');
    }
  });
});
