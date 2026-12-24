/**
 * Trust Center (#271, #280): redaction, recorded inputs and completeness rows, what
 * each row cannot show, the signer apart from the signature, and what the cart
 * export does before it is confirmed.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { CapsuleVerifyResult } from '@/lib/api';
import { buildTrustChecks, trustSummary, trustVerdict } from '@/components/dashboard/trust/checks';
import TrustChecks from '@/components/dashboard/trust/TrustChecks';
import { verificationExport } from '@/components/dashboard/trust/safeExport';

// A server without the preview route: the confirmation then says it in general words.
vi.mock('@/lib/api', () => ({
  api: {
    exportEvidenceCart: vi.fn(),
    previewEvidenceCart: vi.fn().mockResolvedValue({ ok: false, status: 404, message: '', unresolved: [] }),
  },
}));

import EvidenceCartPanel from '@/components/dashboard/EvidenceCartPanel';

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

function run(patch: Partial<CapsuleVerifyResult>) {
  const result = { ...ANCHORED, ...patch } as CapsuleVerifyResult;
  const checks = buildTrustChecks(result);
  const row = (id: string) => checks.find(c => c.id === id)!;
  return { result, checks, row, verdict: trustVerdict(result, checks) };
}

const PROOF = ANCHORED.redaction_proof!;

describe('redaction, recorded inputs and completeness rows', () => {
  it('passes them for a sealed, unchanged capsule and traces the proof digest', () => {
    const { row, verdict } = run({});
    for (const id of ['redaction', 'recorded-inputs', 'capture-completeness']) {
      expect(row(id).status).toBe('passed');
    }
    expect(row('redaction').evidence).toContain(PROOF.sha256);
    expect(verdict.headline).toBe('Every check passed.');
  });

  it.each([
    ['no proof in the capsule', { redaction_proof: { ...PROOF, present: false, sha256: null } }],
    ['a proof that cannot be read', { redaction_proof: { ...PROOF, usable: false } }],
    ['a proof added after sealing', { not_covered_by_seal: ['redaction-proof.json'] }],
    ['findings left unredacted', { redaction_proof: { ...PROOF, unsafe_skips: 2 } }],
    ['no per-file digests', { not_covered_by_seal: null }],
    ['a server that does not report it', { redaction_proof: undefined }],
  ])('a hidden or unbound redaction proof is not a pass: %s', (_name, patch) => {
    const { row, verdict } = run(patch as Partial<CapsuleVerifyResult>);
    expect(row('redaction').status).toBe('not_established');
    expect(verdict.tone).not.toBe('passed');
  });

  it.each(['modified after sealing', 'missing'])('a proof %s fails', (what) => {
    const { row, verdict } = run({
      valid: false, evidence_digests_ok: false,
      binding_errors: [`evidence file ${what}: redaction-proof.json`],
    });
    expect(row('redaction').status).toBe('failed');
    expect(verdict.tone).toBe('failed');
  });

  it('judges recorded inputs, and says when there are none', () => {
    expect(run({ recorded_inputs: { input_files: 0, asset_records: 0 } }).row('recorded-inputs').status)
      .toBe('not_applicable');
    expect(run({ not_covered_by_seal: ['inputs/added.txt'] }).row('recorded-inputs').status)
      .toBe('not_established');
    expect(run({
      valid: false, evidence_digests_ok: false,
      binding_errors: ['evidence file modified after sealing: assets.jsonl'],
    }).row('recorded-inputs').status).toBe('failed');
    expect(run({ recorded_inputs: undefined }).row('recorded-inputs').status).toBe('not_established');
  });

  // Named by the signed manifest, so the server lists it as unsealed, not as uncovered.
  it.each([
    ['redaction', 'redaction-proof.json'],
    ['recorded-inputs', 'assets.jsonl'],
  ])('the %s row is not a pass for %s added after sealing', (id, name) => {
    const { row } = run({ valid: false, capsule_binding_ok: false, unsealed_refs: [name] });
    expect(row(id).status).toBe('not_established');
    expect(row(id).reason).toContain('added after sealing');
  });

  it('never passes completeness for an incomplete capture', () => {
    const { row, verdict } = run({ capture_incomplete: 'capture stopped before its last write' });
    expect(row('capture-completeness').status).toBe('not_established');
    expect(verdict.headline).toMatch(/^Capture incomplete/);
  });

  it.each([
    [2, '2 line(s) of the record are not valid JSON objects'],
    [null, 'was not checked'],
    [undefined, 'was not checked'],
  ])('never passes completeness when unreadable_lines is %s', (unreadable_lines, reason) => {
    const { row, verdict } = run({ unreadable_lines });
    expect(row('capture-completeness').status).toBe('not_established');
    expect(row('capture-completeness').reason).toContain(reason);
    expect(verdict.tone).toBe('partial');
  });

  it('a file the seal does not cover is not "every check passed"', () => {
    const { verdict } = run({ not_covered_by_seal: ['outputs/added.txt'] });
    expect(verdict.tone).toBe('partial');
    expect(verdict.headline).toBe('Partially established: 1 file is not covered by the seal.');
  });
});

describe('each row says how it was checked and what it cannot show', () => {
  it('in the list, the summary and the JSON copy', () => {
    const { result, checks } = run({});
    for (const c of checks) {
      expect(c.method.length).toBeGreaterThan(10);
      expect(c.limitation.length).toBeGreaterThan(10);
    }
    render(<TrustChecks result={result} runId="R1" />);
    expect(screen.getAllByText('How it was checked')).toHaveLength(checks.length);
    expect(screen.getAllByText('What it does not show')).toHaveLength(checks.length);
    expect(trustSummary('R1', result)).toContain(`Does not show: ${checks[0].limitation}`);
    const [first] = verificationExport('R1', result).checks;
    expect([first.method, first.limitation]).toEqual([checks[0].method, checks[0].limitation]);
  });
});

describe('a valid signature is told apart from a trusted signer', () => {
  it('in the verdict text and in the accessible names', () => {
    const { result, verdict } = run({ identity_trust: 'self-asserted', ca_chain_checked: false, ca_chain_ok: null });
    expect(verdict.headline).toContain('the signature is valid, but the signer is not trusted');
    render(<TrustChecks result={result} runId="R1" />);
    expect(screen.getByRole('article', { name: 'Signature (DSSE ECDSA P-256) Passed' })).toBeInTheDocument();
    expect(screen.getByRole('article', { name: 'Signer identity (CA trust anchor) Not established' }))
      .toBeInTheDocument();
    expect(screen.getByRole('region', { name: /every check, one by one/i }))
      .toHaveAccessibleDescription(expect.stringContaining('signer is not trusted'));
  });

  it('also when the signer chain fails', () => {
    const { verdict } = run({ valid: false, ca_chain_ok: false });
    expect(verdict.headline).toContain('the signature is valid, but the signer is not trusted');
  });
});

describe('the cart export says what it will do before it is confirmed', () => {
  beforeEach(() => {
    sessionStorage.setItem('nova.evidenceCart.v1', JSON.stringify([{ kind: 'run', ref: 'R1', added_at: 't' }]));
  });

  it('names the file it writes, the signing key it may create and the audit entry', async () => {
    render(<EvidenceCartPanel />);
    fireEvent.click(screen.getByTestId('cart-export'));
    const dialog = screen.getByRole('dialog', { name: 'Confirm cart export' });
    await waitFor(() => expect(dialog).toHaveTextContent('writes a new .zip in the server’s evidence directory'));
    expect(dialog).toHaveTextContent('if it has no signing key yet, one is created now and kept');
    expect(dialog).toHaveTextContent('adds an entry to the audit log');
  });
});
