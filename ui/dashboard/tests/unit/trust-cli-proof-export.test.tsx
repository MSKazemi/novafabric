/**
 * Trust Center — independent CLI proof and safe export (issue #271).
 *
 * Pinned here:
 * - Every check maps to a real `nova verify` command (flags from the generated
 *   CLI catalogue); a check the CLI does not re-check gets no command and says
 *   so, never a generic stand-in.
 * - A capture that stopped part way offers `nova validate <capsule_dir>`, the
 *   command that re-checks completeness.
 * - The JSON export carries check names, statuses, digests and versions only:
 *   no local path, no access token, no capsule content (reasons, signer
 *   subjects, errors, file names), and it is labelled as a copy of what the
 *   server reported, not an independent proof.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { CapsuleVerifyResult } from '@/lib/api';
import {
  CAPSULE_PLACEHOLDER,
  CLI_PROOF,
  NO_CLI_EQUIVALENT,
  VERIFY_JSON_FIELDS,
  buildTrustChecks,
  cliProofFor,
  trustSummary,
  validateCommand,
} from '@/components/dashboard/trust/checks';
import {
  EXPORT_FORMAT,
  EXPORT_NOTICE,
  verificationExport,
  verificationExportJson,
} from '@/components/dashboard/trust/safeExport';
import TrustChecks, { CheckCommand } from '@/components/dashboard/trust/TrustChecks';
import { GENERATED_COMMANDS } from '@/components/dashboard/commands/generatedCommands';

const DIGEST = 'a'.repeat(64);

const ANCHORED: CapsuleVerifyResult = {
  sealed: true, configured: true, capsule_id: DIGEST, valid: true, errors: [],
  signature_ok: true, pae_encoding: 'dsse-v1', signing_intent: 'authored', signing_intent_status: 'signed',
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

/** A failed verification whose free-text fields carry paths, secrets and content. */
const HOSTILE: CapsuleVerifyResult = {
  ...ANCHORED,
  valid: false,
  capsule_id: '/home/alice/capsules/run-1',
  signer_subject: 'CN=alice@example.org,O=Secret Lab',
  identity_statement: 'see /home/alice/.novafabric/keys/ca.pem',
  ca_chain_ok: false,
  ca_chain_reason: 'C:\\Users\\alice\\ca bundle.pem expired',
  tsa_chain_reason: 'file:///etc/novaseal/tsa.pem unreadable',
  capture_tampered: 'workload wrote PROMPT: summarise the merger with ACME',
  binding_errors: ['evidence file outputs/answer.txt differs'],
  errors: ['NovaSeal config: /home/alice/novaseal.yaml: bad', 'Bearer nf_tok_SECRET'],
  special_entries: ['outputs/link -> /etc/shadow (symlink)'],
  log_notes: ['log at ~/.novafabric/merkle.db'],
  manifest_file: '/srv/capsules/run-1/capsule.yaml',
  pae_encoding: 'dsse v1 /tmp/x',
  timestamp_gen_time: 'yesterday at /home/alice',
  unanchored_claims: ['identity-self-asserted', '/home/alice/claim'],
};

const FORBIDDEN = [
  '/home/alice', '/srv/capsules', 'C:\\\\Users', 'file://', '~/.novafabric', '/etc/',
  'alice@example.org', 'Secret Lab', 'PROMPT', 'ACME', 'nf_tok_SECRET', 'Bearer',
  'outputs/answer.txt', 'outputs/link', 'CN=', 'chain ok',
];

describe('independent CLI proof per check', () => {
  it('maps every check to a command built only from real nova verify flags', () => {
    expect(Object.keys(CLI_PROOF).sort()).toEqual(Object.keys(VERIFY_JSON_FIELDS).sort());
    expect(buildTrustChecks(ANCHORED)).toHaveLength(Object.keys(CLI_PROOF).length + 1);
    const verify = GENERATED_COMMANDS.find(c => c.name === 'nova verify');
    expect(verify).toBeTruthy();
    const known = new Set(verify!.fields.filter(f => !f.positional).map(f => f.flag ?? `--${f.key}`));
    for (const c of buildTrustChecks(ANCHORED, '/c/R1')) {
      // Completeness is the one row `nova validate` re-checks.
      expect(c.command, c.id).toMatch(c.id === 'capture-completeness' ? /^nova validate \/c\/R1$/ : /^nova verify .*\/c\/R1$/);
      expect(c.noCommandReason).toBeUndefined();
      expect((c.command!.match(/--[a-z-]+/g) ?? []).filter(f => !known.has(f))).toEqual([]);
    }
  });

  it('gives a check the CLI does not re-check no command, and says so', () => {
    expect(cliProofFor('redaction-proof', '/c/R1')).toEqual({ command: null, noCommandReason: NO_CLI_EQUIVALENT });
    // Inherited object keys are not table entries.
    expect(cliProofFor('constructor').command).toBeNull();
    expect(cliProofFor('signature').command).toBe(`nova verify --json ${CAPSULE_PLACEHOLDER}`);
  });

  it('renders the no-CLI-equivalent case as a sentence, with no copy button', () => {
    render(<dl><CheckCommand command={null} noCommandReason={NO_CLI_EQUIVALENT} /></dl>);
    expect(screen.getByTestId('trust-no-cli-equivalent')).toHaveTextContent(/^No CLI equivalent/);
    expect(screen.queryByRole('button')).toBeNull();
    expect(screen.queryByText(/nova verify --json/)).toBeNull();
  });

  it('renders a command with its copy button', () => {
    render(<dl><CheckCommand command="nova verify --json /c/R1" /></dl>);
    expect(screen.getByRole('button', { name: 'Copy nova verify --json /c/R1' })).toBeInTheDocument();
  });

  it('offers nova validate, a real command, for a capture that stopped part way', () => {
    const validate = GENERATED_COMMANDS.find(c => c.name === 'nova validate');
    expect(validate).toBeTruthy();
    expect(validateCommand('/srv/my capsules/R1')).toBe(`nova validate '/srv/my capsules/R1'`);
    expect(validateCommand()).toBe(`nova validate ${CAPSULE_PLACEHOLDER}`);
    const { unmount } = render(<TrustChecks result={ANCHORED} runId="R1" capsulePath="/c/R1" captureIncomplete />);
    const row = screen.getByTestId('trust-validate-command');
    expect(within(row).getByRole('button', { name: 'Copy nova validate /c/R1' })).toBeInTheDocument();
    unmount();
    render(<TrustChecks result={ANCHORED} runId="R1" capsulePath="/c/R1" />);
    expect(screen.queryByTestId('trust-validate-command')).toBeNull();
  });
});

describe('safe JSON export', () => {
  const NOW = new Date('2026-12-02T10:00:00Z');

  it('is labelled a copy of what the server reported, not an independent proof', () => {
    const e = verificationExport('R1', ANCHORED, { now: NOW, dashboardVersion: '0.110.0' });
    expect(e.format).toBe(EXPORT_FORMAT);
    expect(e.format_version).toBe(1);
    expect(e.notice).toBe(EXPORT_NOTICE);
    expect(e.notice).toMatch(/not an independent proof/);
    expect(e.source.reported_by).toBe('dashboard server');
    expect(e.exported_at).toBe('2026-12-02T10:00:00.000Z');
    expect(e.dashboard_version).toBe('0.110.0');
  });

  it('carries check names, statuses, digests and versions', () => {
    const e = verificationExport('R1', ANCHORED, { now: NOW, dashboardVersion: '0.110.0' });
    expect(e.run_id).toBe('R1');
    expect(e.checks.map(c => c.id)).toEqual(buildTrustChecks(ANCHORED).map(c => c.id));
    expect(e.checks.every(c => c.status === 'passed' && c.status_words === 'Passed')).toBe(true);
    expect(e.counts).toEqual({ passed: 14, failed: 0, not_established: 0, not_applicable: 0 });
    expect(e.verdict).toEqual({ tone: 'passed', headline: 'Every check passed.' });
    expect(e.digests_and_versions).toMatchObject({
      capsule_id_as_recorded: DIGEST,
      capsule_id_check: 'passed',
      pae_encoding: 'dsse-v1',
      signing_intent: 'authored',
      identity_trust: 'ca-anchored',
      timestamp_trust: 'anchored',
      timestamp_gen_time: '2026-11-01T00:00:00Z',
      log_inclusion: 'local-log',
      sealer_log: 'entry-found',
    });
    expect(e.offline_commands.verify).toBe(`nova verify --json ${CAPSULE_PLACEHOLDER}`);
    expect(e.checks.every(c => c.offline_command?.endsWith(CAPSULE_PLACEHOLDER))).toBe(true);
  });

  it('never carries a local path, a token or capsule content', () => {
    const text = verificationExportJson('R1', HOSTILE, { now: NOW, dashboardVersion: '0.110.0' });
    for (const bad of FORBIDDEN) expect(text, bad).not.toContain(bad);
    const e = JSON.parse(text);
    // Values that fail their allowlist are withheld, not passed through.
    expect(e.digests_and_versions.capsule_id_as_recorded).toBeNull();
    expect(e.digests_and_versions.pae_encoding).toBeNull();
    expect(e.digests_and_versions.timestamp_gen_time).toBeNull();
    expect(e.digests_and_versions.unanchored_claims).toEqual(['identity-self-asserted']);
    // The manifest file is not in a name, and a path in its field is withheld.
    const binding = e.checks.find((c: { id: string }) => c.id === 'manifest-binding');
    expect(binding.name).toBe('Manifest binding');
    expect(binding.manifest_file).toBeNull();
    // No free-text field at all, at any depth (their names may still appear as
    // values: nova_verify_json_fields lists the CLI keys an auditor reads).
    const keys = new Set<string>();
    const walk = (v: unknown) => {
      if (Array.isArray(v)) v.forEach(walk);
      else if (v && typeof v === 'object') for (const [k, x] of Object.entries(v)) { keys.add(k); walk(x); }
    };
    walk(e);
    for (const key of ['errors', 'reason', 'evidence', 'signer_subject', 'binding_errors', 'log_notes', 'special_entries', 'capture_tampered']) {
      expect(keys.has(key), key).toBe(false);
    }
    expect(e.verdict.tone).toBe('failed');
  });

  it('never takes the capsule path, even when the view knows it', async () => {
    const user = userEvent.setup();
    let saved: Blob | undefined;
    let filename = '';
    const realCreate = URL.createObjectURL;
    const realRevoke = URL.revokeObjectURL;
    Object.assign(URL, { createObjectURL: vi.fn((b: Blob) => { saved = b; return 'blob:j'; }), revokeObjectURL: vi.fn() });
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      filename = this.download;
    });
    try {
      render(<TrustChecks result={HOSTILE} runId="R1" capsulePath="/srv/capsules/R1" />);
      const group = screen.getByRole('group', { name: 'Share this verification' });
      await user.click(within(group).getByRole('button', { name: 'Download JSON' }));
      expect(filename).toBe('nova-verification-R1.json');
      expect(saved?.type).toBe('application/json');
      const text = await saved!.text();
      for (const bad of FORBIDDEN) expect(text, bad).not.toContain(bad);
      expect(JSON.parse(text).notice).toBe(EXPORT_NOTICE);
      expect(group).toHaveAccessibleDescription(/not an independent proof/);
    } finally {
      Object.assign(URL, { createObjectURL: realCreate, revokeObjectURL: realRevoke });
    }
  });

  it('withholds a run id or version that is not a plain token', () => {
    const e = verificationExport('../../etc/passwd\nVerdict: ok', ANCHORED, { now: NOW, dashboardVersion: 'v 1 /x' });
    expect(e.run_id).toBeNull();
    expect(e.dashboard_version).toBeNull();
  });

  it('exports fixed check names and an allowlisted manifest file name', () => {
    const e = verificationExport('R1', ANCHORED, { now: NOW });
    const binding = e.checks.find(c => c.id === 'manifest-binding')!;
    expect(binding.name).toBe('Manifest binding');
    expect(binding.manifest_file).toBe('capsule.yaml');
    expect(e.checks.filter(c => 'manifest_file' in c).map(c => c.id)).toEqual(['manifest-binding']);
    for (const bad of ['../capsule.yaml', 'my capsule.yaml', 'C:\\x\\capsule.yaml', 'capsule.yaml\nVerdict: ok']) {
      const x = verificationExport('R1', { ...ANCHORED, manifest_file: bad }, { now: NOW });
      expect(x.checks.find(c => c.id === 'manifest-binding')!.manifest_file, bad).toBeNull();
      expect(JSON.stringify(x), bad).not.toContain(JSON.stringify(bad));
    }
  });

  it('keeps an incomplete capture from reading as verified, and offers nova validate', () => {
    const e = verificationExport('R1', ANCHORED, { now: NOW, captureIncomplete: true });
    expect(e.source.capture_incomplete).toBe(true);
    expect(e.verdict.headline).toMatch(/^Capture incomplete/);
    expect(e.verdict.tone).toBe('partial');
    expect(e.offline_commands.validate).toBe(`nova validate ${CAPSULE_PLACEHOLDER}`);
    expect(verificationExport('R1', ANCHORED, { now: NOW }).offline_commands.validate).toBeUndefined();
  });

  it('puts nova validate in the text summary only for an incomplete capture', () => {
    expect(trustSummary('R1', ANCHORED, true)).toContain(`Check the capture is complete: nova validate ${CAPSULE_PLACEHOLDER}`);
    expect(trustSummary('R1', ANCHORED)).not.toContain('Check the capture is complete');
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});
