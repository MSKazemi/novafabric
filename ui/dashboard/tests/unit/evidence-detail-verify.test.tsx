/**
 * Evidence detail "Verify bundle" (review r8).
 *
 * The panel used to verify one DSSE signature in the browser, against a certificate
 * path real bundles do not have, ignoring every member digest. It now shows the
 * verdict of the server's verifier -- the same recipe as `nova verify <bundle>.zip` --
 * and only a fully signed bundle with an operator-anchored signer is a check mark.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import EvidenceTab from '@/components/dashboard/tabs/EvidenceTab';
import EvidenceDetailPanel from '@/components/evidence/EvidenceDetail';
import { api, ServeApiError, type EvidenceDetail, type VerifyResult } from '@/lib/api';

const DETAIL: EvidenceDetail = {
  bundle_id: 'b1',
  run_id: 'r1',
  timestamp: '2026-10-23T00:00:00Z',
  size_bytes: 1024,
  manifest: {},
  dsse_statement: {},
  dsse_envelope: {},
  signing_key_fingerprint: 'sha256:abc',
  files: [],
};

const OK: VerifyResult = {
  bundle_id: 'b1',
  run_id: 'r1',
  valid: true,
  signature_ok: true,
  timestamp_ok: null,
  log_integrity_ok: null,
  seal_available: false,
  errors: [],
  signer_trust: 'anchored',
  signer_fingerprints: ['sha256:abc'],
  members_signed: true,
  unsigned_members: [],
};

async function verifyWith(result: VerifyResult): Promise<void> {
  vi.spyOn(api, 'getEvidenceDetail').mockResolvedValue(DETAIL);
  vi.spyOn(api, 'verifyEvidence').mockResolvedValue(result);
  render(<EvidenceDetailPanel bundleId="b1" onBack={() => {}} />);
  fireEvent.click(await screen.findByRole('button', { name: /verify bundle/i }));
}

afterEach(() => vi.restoreAllMocks());

describe('EvidenceDetail verify', () => {
  it('asks the server verifier, never verifies in the browser', async () => {
    await verifyWith(OK);
    await waitFor(() => expect(api.verifyEvidence).toHaveBeenCalledWith('b1'));
  });

  it('gives a terminal command for the file the download saves', async () => {
    await verifyWith(OK);
    // Where the server keeps the bundle depends on its environment; the download does not.
    expect(screen.getByText('nova verify evidence-b1.zip')).toBeTruthy();
    expect(screen.getByText(/on the downloaded bundle/)).toBeTruthy();
  });

  it('is a check mark only for a fully signed bundle with an anchored signer', async () => {
    await verifyWith(OK);
    expect(await screen.findByText(/operator-trusted key/)).toBeTruthy();
    expect(screen.queryByText(/^⚠/)).toBeNull();
  });

  it('warns, not passes, when the signer is not pinned', async () => {
    await verifyWith({ ...OK, signer_trust: 'unanchored' });
    expect(await screen.findByText(/not pinned/)).toBeTruthy();
    expect(screen.queryByText(/operator-trusted key/)).toBeNull();
  });

  it('warns and lists unsigned members of a legacy bundle', async () => {
    await verifyWith({ ...OK, members_signed: false, unsigned_members: ['README.md'] });
    expect(await screen.findByText(/not covered by any signature/)).toBeTruthy();
    expect(screen.getByText('README.md')).toBeTruthy();
  });

  it('is not a check mark when a signed run statement says its seal left files out', async () => {
    const note = 'run r1: seal predates per-file digests; files not individually covered';
    await verifyWith({ ...OK, seal_notes: [note] });
    expect(await screen.findByText(/did not cover every file/)).toBeTruthy();
    expect(screen.getByText(note)).toBeTruthy();
    expect(screen.queryByText(/operator-trusted key/)).toBeNull();
  });

  it('keeps the unpinned-signer warning next to a seal note', async () => {
    await verifyWith({ ...OK, signer_trust: 'unanchored', seal_notes: ['run r1: note'] });
    expect(await screen.findByText(/did not cover every file.*not pinned/)).toBeTruthy();
  });

  it('says a selection is partial, before anything else, even with a trusted signer', async () => {
    const scope = 'PARTIAL hand-over: this bundle holds 2 of the 5 runs its producer listed; 3 left out';
    await verifyWith({ ...OK, scope_note: scope, seal_notes: ['run r1: note'] });
    expect(await screen.findByText(/holds 2 of the 5 runs/)).toBeTruthy();
    expect(screen.getByText('run r1: note')).toBeTruthy();
    expect(screen.queryByText(/operator-trusted key/)).toBeNull();
  });

  it('fails with the server errors for an invalid bundle', async () => {
    await verifyWith({ ...OK, valid: false, errors: ['README.md: digest mismatch'] });
    expect(await screen.findByText(/Verification FAILED/)).toBeTruthy();
    expect(screen.getByText('README.md: digest mismatch')).toBeTruthy();
  });

  // An archive the verifier cannot accept (a second manifest.json, a member the ZIP index
  // points to at a wrong offset) is answered 422 with `valid: false`: that is a verdict.
  it('fails for a refusal that carries the verdict "not valid", with the server\'s reason', async () => {
    const reason = "Bundle 'b1' holds more than one manifest.json.";
    vi.spyOn(api, 'getEvidenceDetail').mockResolvedValue(DETAIL);
    vi.spyOn(api, 'verifyEvidence').mockRejectedValue(
      new ServeApiError(422, reason, undefined, { detail: reason, valid: false }),
    );
    render(<EvidenceDetailPanel bundleId="b1" onBack={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: /verify bundle/i }));
    const status = screen.getByRole('status');
    await waitFor(() => expect(status).toHaveTextContent(/Verification FAILED/));
    expect(status).toHaveTextContent(reason);
    expect(status).not.toHaveTextContent(/Not verified|says nothing|✓/);
    expect(status.querySelector('[class*="status-failure"]')).not.toBeNull();
  });

  it('says "Not verified" after a 422 that carries no verdict', async () => {
    vi.spyOn(api, 'getEvidenceDetail').mockResolvedValue(DETAIL);
    vi.spyOn(api, 'verifyEvidence').mockRejectedValue(
      new ServeApiError(422, 'a capsule file is not a regular file', undefined, {
        detail: 'a capsule file is not a regular file',
      }),
    );
    render(<EvidenceDetailPanel bundleId="b1" onBack={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: /verify bundle/i }));
    const status = screen.getByRole('status');
    await waitFor(() => expect(status).toHaveTextContent(/^Not verified/));
    expect(status).not.toHaveTextContent(/FAILED|✗|✓/);
  });

  it.each([
    ['a refusal', new ServeApiError(403, 'read-only credential'), /read-only credential/],
    ['a gateway timeout', new ServeApiError(504, '504 Gateway Timeout'), /504 Gateway Timeout/],
    ['a lost connection', new TypeError('Failed to fetch'), /Failed to fetch/],
  ])('says "Not verified" after %s, never that the bundle failed, and can be asked again', async (_how, error, reason) => {
    vi.spyOn(api, 'getEvidenceDetail').mockResolvedValue(DETAIL);
    vi.spyOn(api, 'verifyEvidence').mockRejectedValueOnce(error).mockResolvedValueOnce(OK);
    render(<EvidenceDetailPanel bundleId="b1" onBack={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: /verify bundle/i }));
    const status = screen.getByRole('status');
    await waitFor(() => expect(status).toHaveTextContent(/^Not verified/));
    expect(status).toHaveTextContent(reason);
    expect(status).not.toHaveTextContent(/✗|✓|FAILED|tampered/);
    expect(status.querySelector('[class*="status-failure"]')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /verify bundle/i }));
    await waitFor(() => expect(status).toHaveTextContent(/operator-trusted key/));
    expect(status).not.toHaveTextContent(/Not verified/);
  });

  it('says "Not verified" for an answer without a verdict', async () => {
    await verifyWith({ ...OK, valid: undefined } as unknown as VerifyResult);
    const status = screen.getByRole('status');
    await waitFor(() => expect(status).toHaveTextContent(/^Not verified: the server returned no verdict/));
    expect(status).not.toHaveTextContent(/✗|✓|FAILED/);
  });

  it('announces the verdict and takes the focus the Verify button had', async () => {
    vi.spyOn(api, 'getEvidenceDetail').mockResolvedValue(DETAIL);
    vi.spyOn(api, 'verifyEvidence').mockResolvedValue(OK);
    render(<EvidenceDetailPanel bundleId="b1" onBack={() => {}} />);
    const button = await screen.findByRole('button', { name: /verify bundle/i });
    const status = screen.getByRole('status');
    button.focus();
    fireEvent.click(button);
    await waitFor(() => expect(status.textContent).toMatch(/operator-trusted key/));
    expect(document.activeElement).toBe(status);
  });

  it('moves the focus into the bundle and back to its row', async () => {
    vi.spyOn(api, 'listEvidence').mockResolvedValue({
      bundles: [{ bundle_id: 'b1', run_id: 'r1', timestamp: '', size_bytes: 10, verified: true }], count: 1,
    } as Awaited<ReturnType<typeof api.listEvidence>>);
    vi.spyOn(api, 'getEvidenceDetail').mockResolvedValue(DETAIL);
    render(<EvidenceTab />);
    const row = await screen.findByRole('button', { name: 'r1: show details for run r1' });
    row.focus();
    fireEvent.click(row);
    const back = await screen.findByRole('button', { name: /Bundles/ });
    await waitFor(() => expect(document.activeElement).toBe(back));
    fireEvent.click(back);
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('button', { name: 'r1: show details for run r1' })));
  });
});

describe('Evidence list verify', () => {
  async function verifyRow(error: ServeApiError) {
    vi.spyOn(api, 'listEvidence').mockResolvedValue({
      bundles: [{ bundle_id: 'b1', run_id: 'r1', timestamp: '', size_bytes: 10, verified: true }], count: 1,
    } as Awaited<ReturnType<typeof api.listEvidence>>);
    vi.spyOn(api, 'verifyEvidence').mockRejectedValue(error);
    render(<EvidenceTab />);
    fireEvent.click(await screen.findByRole('button', { name: 'Verify' }));
  }

  it('shows a refusal that carries the verdict "not valid" as invalid, with the reason', async () => {
    const reason = "Bundle 'b1' is not a valid ZIP.";
    await verifyRow(new ServeApiError(422, reason, undefined, { detail: reason, valid: false }));
    expect(await screen.findByText(`Verification FAILED: ${reason}`)).toBeTruthy();
    expect(screen.getByTitle(reason)).toHaveTextContent(/^invalid ✗/);
    expect(screen.queryByText(/Not verified/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Verify' })).toBeNull();
  });

  it('keeps "Not verified" for a refusal without a verdict', async () => {
    await verifyRow(new ServeApiError(504, '504 Gateway Timeout'));
    expect(await screen.findByText('Not verified: 504 Gateway Timeout')).toBeTruthy();
    expect(screen.queryByText(/FAILED|invalid/)).toBeNull();
  });
});

describe('EvidenceDetail hidden files', () => {
  it('says how many files the server left out for this token', async () => {
    vi.spyOn(api, 'getEvidenceDetail').mockResolvedValue({ ...DETAIL, withheld_files: 2 });
    render(<EvidenceDetailPanel bundleId="b1" onBack={() => {}} />);
    expect(await screen.findByText(/2 hidden files are not shown to this token/)).toBeTruthy();
    expect(screen.getByText('0 files listed')).toBeTruthy();
  });

  it('says nothing of the kind when nothing was left out', async () => {
    vi.spyOn(api, 'getEvidenceDetail').mockResolvedValue(DETAIL);
    render(<EvidenceDetailPanel bundleId="b1" onBack={() => {}} />);
    expect(await screen.findByText('0 files in bundle')).toBeTruthy();
    expect(screen.queryByText(/not shown to this token/)).toBeNull();
  });
});
