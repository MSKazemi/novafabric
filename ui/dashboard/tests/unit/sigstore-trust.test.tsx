/**
 * The Sigstore panels must say what the capsule itself showed: a signature over a
 * manifest says nothing about the seal or about what the capture recorded.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const sigstoreSign = vi.fn();
const sigstoreVerify = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    sigstoreSign: (...a: unknown[]) => sigstoreSign(...a),
    sigstoreVerify: (...a: unknown[]) => sigstoreVerify(...a),
  },
}));
vi.mock('@/lib/capabilities', () => ({
  FEATURE_EXTRAS: { sigstore: 'sigstore' },
  installCommand: () => '',
  useExtraState: () => ({ state: 'available', loading: false }),
}));

import SigstoreSignPanel from '@/components/dashboard/tabs/seal/SigstoreSignPanel';
import SigstoreVerifyPanel from '@/components/dashboard/tabs/seal/SigstoreVerifyPanel';

const clean = { seal_check: 'verified', capture_incomplete: false, capture_tampered: null };
const signed = {
  ok: true, capsule_id: 'run-1', bundle_path: '/h/run-1.bundle.json',
  log_index: 1, identity: null, note: 'stored',
};
const verified = {
  ok: true, capsule_id: 'run-1', valid: true, identity: null, rekor_log_index: 1, error: null,
};

async function sign() {
  render(<SigstoreSignPanel runIds={[]} />);
  fireEvent.change(screen.getByLabelText('Capsule ID to sign'), { target: { value: 'run-1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Sign with Sigstore' }));
  fireEvent.click(screen.getByRole('button', { name: 'Sign and publish' }));
  await screen.findByText(/Sigstore bundle stored/);
}

async function verify() {
  render(<SigstoreVerifyPanel runIds={[]} />);
  fireEvent.change(screen.getByLabelText('Capsule ID to verify'), { target: { value: 'run-1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Verify Sigstore Bundle' }));
  await screen.findByText(/^(VALID|INVALID)$/);
}

describe('Sigstore panels and the capsule trust flags', () => {
  beforeEach(() => {
    sigstoreSign.mockReset();
    sigstoreVerify.mockReset();
  });

  it('lists each flag after signing a flagged capsule', async () => {
    sigstoreSign.mockResolvedValue({
      ...signed, seal_check: 'invalid', capture_incomplete: true, capture_tampered: 'outputs replaced',
    });
    await sign();
    expect(screen.getByText('Capsule seal: FAILED')).toBeTruthy();
    expect(screen.getByText(/capture_incomplete/)).toBeTruthy();
    expect(screen.getByText(/capture_tampered.*outputs replaced/)).toBeTruthy();
  });

  it('shows no flag for a sealed, complete capsule', async () => {
    sigstoreSign.mockResolvedValue({ ...signed, ...clean });
    await sign();
    expect(screen.getByText('Capsule seal: verified')).toBeTruthy();
    expect(screen.queryByText(/capture_/)).toBeNull();
  });

  it('does not let a VALID signature read as a checked seal', async () => {
    sigstoreVerify.mockResolvedValue({ ...verified, ...clean, seal_check: 'absent' });
    await verify();
    expect(screen.getByText('Capsule seal: not checked (the capsule carries no seal)')).toBeTruthy();
  });

  it('says so when the server reports no seal check', async () => {
    sigstoreVerify.mockResolvedValue(verified);
    await verify();
    expect(screen.getByText('Capsule seal: not checked (the server did not report it)')).toBeTruthy();
  });
});
