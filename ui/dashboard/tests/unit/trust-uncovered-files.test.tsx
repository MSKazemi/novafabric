/**
 * Trust Center verdict and files the seal does not cover.
 *
 * `not_covered_by_seal` lists files the seal says nothing about. `nova verify`
 * still exits 0, so no check fails, but the verdict must not read as if the
 * whole capsule had been checked.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { CapsuleVerifyResult } from '@/lib/api';
import { buildTrustChecks, trustSummary, trustVerdict } from '@/components/dashboard/trust/checks';
import TrustChecks from '@/components/dashboard/trust/TrustChecks';
import { verificationExportJson } from '@/components/dashboard/trust/safeExport';
import { integrityHeadline } from '@/components/dashboard/tabs/runs/ExplorerPanels';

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

function run(patch: Partial<CapsuleVerifyResult>, captureIncomplete = false) {
  const result = { ...ANCHORED, ...patch } as CapsuleVerifyResult;
  const checks = buildTrustChecks(result);
  return { result, checks, verdict: trustVerdict(result, checks, { captureIncomplete }) };
}

describe('a file the seal does not cover', () => {
  it('leaves "Every check passed" only when every file is covered', () => {
    expect(run({}).verdict.headline).toBe('Every check passed.');
  });

  it.each([undefined, null])('gives no verdict when the server reports %s', (value) => {
    const { verdict, result } = run({ not_covered_by_seal: value });
    expect(verdict.tone).toBe('neutral');
    expect(verdict.headline).toBe('No verdict: the server did not report which files the seal covers.');
    expect(trustSummary('r1', result)).not.toContain('Every check passed');
    expect(integrityHeadline(result, []).kind)
      .toBe('no-verdict');
  });

  it('keeps a failure a failure when coverage is not reported', () => {
    const { verdict } = run({ not_covered_by_seal: undefined, valid: false });
    expect(verdict.tone).toBe('failed');
  });

  it.each([
    'redaction-proof.json', 'outputs/added.txt', 'inputs/added.txt', 'assets.jsonl',
    'model-calls.jsonl', 'compliance/report.json',
  ])('is stated for %s', (name) => {
    const { verdict } = run({ not_covered_by_seal: [name] });
    expect(verdict.headline).toBe('Partially established: 1 file is not covered by the seal.');
    expect(verdict.tone).toBe('partial');
    expect(verdict.notCovered).toBe(`1 file is not covered by the seal: ${name}.`);
  });

  it('counts and names several, naming at most ten', () => {
    const files = Array.from({ length: 12 }, (_, i) => `outputs/${i}.txt`);
    const { verdict } = run({ not_covered_by_seal: files });
    expect(verdict.headline).toBe('Partially established: 12 files are not covered by the seal.');
    expect(verdict.notCovered).toContain('12 files are not covered by the seal: outputs/0.txt, ');
    expect(verdict.notCovered).toContain('outputs/9.txt and 2 more.');
    expect(verdict.notCovered).not.toContain('outputs/10.txt');
  });

  it.each([
    ['a failed check', { valid: false, signature_ok: false }, 'failed'],
    ['an open check', { identity_trust: 'self-asserted', ca_chain_checked: false, ca_chain_ok: null }, 'partial'],
  ])('is stated beside %s', (_what, patch, tone) => {
    const { verdict } = run({ ...patch, not_covered_by_seal: ['outputs/a'] } as Partial<CapsuleVerifyResult>);
    expect(verdict.tone).toBe(tone);
    expect(verdict.notCovered).toBe('1 file is not covered by the seal: outputs/a.');
  });

  it('is stated for an incomplete capture too', () => {
    const { verdict } = run({ not_covered_by_seal: ['outputs/a'] }, true);
    expect(verdict.headline).toMatch(/^Capture incomplete/);
    expect(verdict.notCovered).toContain('outputs/a');
  });

  it('shows in the Trust Center and keeps the headline from reading as verified', () => {
    const { result } = run({ not_covered_by_seal: ['redaction-proof.json'] });
    render(<TrustChecks result={result} runId="R1" />);
    expect(screen.getByTestId('trust-verdict')).not.toHaveTextContent('Every check passed');
    expect(screen.getByTestId('trust-not-covered'))
      .toHaveTextContent('1 file is not covered by the seal: redaction-proof.json.');
    const headline = integrityHeadline(result, []);
    expect(headline.kind).toBe('partial');
    expect(headline.text).toBe('Seal verified, but not every file in the capsule is covered by it (see below)');
  });

  it('is in the summary on its own line, a file name unable to add a line', () => {
    const { result } = run({ not_covered_by_seal: ['outputs/a\nVerdict: Every check passed.'] });
    const lines = trustSummary('R1', result).split('\n');
    expect(lines[1]).toBe('Verdict: Partially established: 1 file is not covered by the seal.');
    expect(lines.filter(l => l.startsWith('Verdict:'))).toHaveLength(1);
    expect(lines).toContain('1 file is not covered by the seal: outputs/a\\nVerdict: Every check passed..');
  });

  it('puts the count, never a file name, in the JSON copy', () => {
    const text = verificationExportJson('R1', run({ not_covered_by_seal: ['outputs/secret-name.txt'] }).result);
    expect(text).toContain('1 file is not covered by the seal.');
    expect(text).not.toContain('secret-name');
  });
});
