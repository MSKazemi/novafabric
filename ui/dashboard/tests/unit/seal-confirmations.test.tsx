import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';

const sigstoreSign = vi.fn();
const sigstoreVerify = vi.fn();
const sealBypass = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    sigstoreSign: (...a: unknown[]) => sigstoreSign(...a),
    sigstoreVerify: (...a: unknown[]) => sigstoreVerify(...a),
    sealBypass: (...a: unknown[]) => sealBypass(...a),
  },
}));
vi.mock('@/lib/capabilities', () => ({
  FEATURE_EXTRAS: { sigstore: 'sigstore' },
  installCommand: () => '',
  useExtraState: () => ({ state: 'available', loading: false }),
}));

import BypassSodPanel from '@/components/dashboard/tabs/seal/BypassSodPanel';
import SigstoreSignPanel from '@/components/dashboard/tabs/seal/SigstoreSignPanel';
import SigstoreVerifyPanel from '@/components/dashboard/tabs/seal/SigstoreVerifyPanel';

const fill = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe('seal actions that change trust ask before they send', () => {
  beforeEach(() => {
    sigstoreSign.mockReset().mockReturnValue(new Promise(() => {}));
    sigstoreVerify.mockReset();
    sealBypass.mockReset().mockReturnValue(new Promise(() => {}));
  });

  it('sends no Sigstore signature before it is confirmed, by click or by Enter', () => {
    render(<SigstoreSignPanel runIds={[]} />);
    fill('Capsule ID to sign', 'run-1');
    fireEvent.click(screen.getByRole('button', { name: 'Sign with Sigstore' }));
    expect(screen.getByRole('dialog').textContent).toMatch(/public transparency log.*cannot be removed/);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    fireEvent.keyDown(screen.getByLabelText('Capsule ID to sign'), { key: 'Enter' });
    expect(sigstoreSign).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Sign and publish' }));
    expect(sigstoreSign).toHaveBeenCalledWith('run-1');
  });

  it('creates no separation-of-duties bypass before it is confirmed', () => {
    render(<BypassSodPanel runIds={[]} />);
    fill('Capsule ID', 'run-1');
    fill('Bypass reason (minimum 50 characters)', 'r'.repeat(50));
    fill('Private key PEM (ECDSA P-256)', 'key');
    fill('Certificate PEM (X.509)', 'cert');
    fireEvent.click(screen.getByRole('button', { name: 'Create SoD bypass' }));
    expect(sealBypass).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Create bypass' }));
    expect(sealBypass).toHaveBeenCalledOnce();
  });

  it('says beside a valid Sigstore result that the signer identity was not checked', async () => {
    sigstoreVerify.mockResolvedValue({
      ok: true, capsule_id: 'run-1', valid: true, identity: 'a@b.example', rekor_log_index: 1,
      error: null, seal_check: 'verified', capture_incomplete: false, capture_tampered: null,
    });
    render(<SigstoreVerifyPanel runIds={[]} />);
    fill('Capsule ID to verify', 'run-1');
    fireEvent.click(screen.getByRole('button', { name: 'Verify Sigstore Bundle' }));
    await screen.findByText('Signer identity not checked against an expected one.');
  });
});
