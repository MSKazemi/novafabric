/**
 * Issue #261, first slice — a proof/verification status never reads as
 * verified while the verifier has not answered, or after it failed.
 *
 * Existing suites pin the verdicts for answers that arrived (trust-checks,
 * capsule-explorer, evidence-detail-verify). This file pins the states in
 * between: request pending, request rejected, a re-verify that is pending or
 * rejected after an earlier pass, and the evidence detail failing to load.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { IntegrityPanel } from '@/components/dashboard/tabs/runs/ExplorerPanels';
import EvidenceDetailPanel from '@/components/evidence/EvidenceDetail';
import { api, type CapsuleVerifyResult, type EvidenceDetail, type VerifyResult } from '@/lib/api';

afterEach(() => vi.restoreAllMocks());

/** A promise the test settles by hand. */
function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

const PASS: CapsuleVerifyResult = {
  sealed: true, configured: true, signature_ok: true, timestamp_ok: true,
  log_integrity_ok: true, valid: true,
};

/** Nothing on screen may read as a passed verification. */
function expectNoSealVerdict() {
  expect(screen.queryByTestId('integrity-verdict')).toBeNull();
  expect(screen.queryByText(/Seal verified/)).toBeNull();
  expect(screen.queryByTestId('trust-checks')).toBeNull();
}

describe('IntegrityPanel while verifying and after a failed request', () => {
  it('shows no verdict while the verifier has not answered', async () => {
    const d = deferred<CapsuleVerifyResult>();
    render(<IntegrityPanel runId="R1" verify={() => d.promise} />);
    fireEvent.click(screen.getByRole('button', { name: 'Verify seal' }));
    expect(await screen.findByText('Loading…')).toBeInTheDocument();
    expectNoSealVerdict();
    await act(async () => { d.resolve(PASS); await d.promise; });
    expect(await screen.findByTestId('integrity-verdict')).toHaveTextContent('Seal verified');
  });

  it('shows the error and no verdict when the request fails', async () => {
    render(<IntegrityPanel runId="R1" verify={() => Promise.reject(new Error('verifier unreachable'))} />);
    fireEvent.click(screen.getByRole('button', { name: 'Verify seal' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('verifier unreachable');
    expectNoSealVerdict();
  });

  it('drops an earlier pass while re-verifying, and does not bring it back when the re-verify fails', async () => {
    let call = 0;
    const second = deferred<CapsuleVerifyResult>();
    const verify = () => (++call === 1 ? Promise.resolve(PASS) : second.promise);
    render(<IntegrityPanel runId="R1" verify={verify} />);
    fireEvent.click(screen.getByRole('button', { name: 'Verify seal' }));
    expect(await screen.findByTestId('integrity-verdict')).toHaveTextContent('Seal verified');

    fireEvent.click(screen.getByRole('button', { name: 'Verify again' }));
    await waitFor(() => expectNoSealVerdict());

    await act(async () => { second.reject(new Error('timeout')); await second.promise.catch(() => {}); });
    expect(await screen.findByRole('alert')).toHaveTextContent('timeout');
    expectNoSealVerdict();
  });
});

describe('EvidenceDetail while verifying and after a failed request', () => {
  const DETAIL: EvidenceDetail = {
    bundle_id: 'b1', run_id: 'r1', timestamp: '2026-10-23T00:00:00Z', size_bytes: 1024,
    manifest: {}, dsse_statement: {}, dsse_envelope: {}, signing_key_fingerprint: 'sha256:abc', files: [],
  };
  const OK: VerifyResult = {
    bundle_id: 'b1', run_id: 'r1', valid: true, signature_ok: true, timestamp_ok: null,
    log_integrity_ok: null, seal_available: false, errors: [], signer_trust: 'anchored',
    signer_fingerprints: ['sha256:abc'], members_signed: true, unsigned_members: [],
  };

  /** No pass mark and no pass sentence. */
  function expectNoBundlePass() {
    expect(screen.queryByText(/^✓/)).toBeNull();
    expect(screen.queryByText(/operator-trusted key/)).toBeNull();
  }

  it('shows no pass while the verifier has not answered', async () => {
    const d = deferred<VerifyResult>();
    vi.spyOn(api, 'getEvidenceDetail').mockResolvedValue(DETAIL);
    vi.spyOn(api, 'verifyEvidence').mockReturnValue(d.promise);
    render(<EvidenceDetailPanel bundleId="b1" onBack={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: /verify bundle/i }));
    expect(await screen.findByRole('button', { name: 'Verifying…' })).toBeDisabled();
    expectNoBundlePass();
    await act(async () => { d.resolve(OK); await d.promise; });
    expect(await screen.findByText(/operator-trusted key/)).toBeInTheDocument();
  });

  it('reads not verified, neither passed nor failed, when the verify request fails', async () => {
    vi.spyOn(api, 'getEvidenceDetail').mockResolvedValue(DETAIL);
    vi.spyOn(api, 'verifyEvidence').mockRejectedValue(new Error('server error 500'));
    render(<EvidenceDetailPanel bundleId="b1" onBack={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: /verify bundle/i }));
    expect(await screen.findByText(/^Not verified: server error 500/)).not.toHaveTextContent(/✗|FAILED/);
    expectNoBundlePass();
  });

  it('offers no verification at all while the bundle is loading or after it failed to load', async () => {
    const d = deferred<EvidenceDetail>();
    vi.spyOn(api, 'getEvidenceDetail').mockReturnValue(d.promise);
    const verifySpy = vi.spyOn(api, 'verifyEvidence');
    render(<EvidenceDetailPanel bundleId="b1" onBack={() => {}} />);
    expect(screen.getByText('Loading…')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /verify bundle/i })).toBeNull();
    expectNoBundlePass();

    await act(async () => { d.reject(new Error('bundle not readable')); await d.promise.catch(() => {}); });
    expect(await screen.findByText('bundle not readable')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /verify bundle/i })).toBeNull();
    expectNoBundlePass();
    expect(verifySpy).not.toHaveBeenCalled();
  });
});
