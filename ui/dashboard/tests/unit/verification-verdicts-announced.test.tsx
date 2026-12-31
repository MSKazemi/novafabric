/**
 * A verification answered below its button and said nothing to a screen reader, so an
 * invalid signature, an inconsistent log or a partial check passed in silence.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const calls = vi.hoisted(() => ({ capsuleVerify: vi.fn(), sealLogVerify: vi.fn() }));
vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return { ...real, api: { ...real.api, ...calls } };
});

import CapsuleVerifyPanel from '@/components/dashboard/tabs/seal/CapsuleVerifyPanel';
import MerkleLogVerifyPanel from '@/components/dashboard/tabs/seal/MerkleLogVerifyPanel';

const said = () => screen.getAllByRole('status').map((n) => n.textContent).join('');

function verifyCapsule(answer: Record<string, unknown>) {
  calls.capsuleVerify.mockResolvedValue(answer);
  render(<CapsuleVerifyPanel runIds={[]} />);
  fireEvent.change(screen.getByRole('combobox', { name: 'Run ID' }), { target: { value: 'run_a' } });
  fireEvent.click(screen.getByRole('button', { name: 'Verify capsule' }));
}

beforeEach(() => { calls.capsuleVerify.mockReset(); calls.sealLogVerify.mockReset(); });

const SEALED = { sealed: true, configured: true, signature_ok: true, timestamp_ok: true, valid: true };

describe('capsule verification', () => {
  it.each([
    [{ ...SEALED }, 'Capsule verification passed.'],
    [{ ...SEALED, signature_ok: false, valid: false }, 'Capsule verification failed.'],
    [{ ...SEALED, timestamp_trust: 'unanchored' }, 'Capsule verification passed, but the timestamp is not anchored.'],
    [{ sealed: false, tampered: true, message: 'files changed' }, 'Capsule verification failed.'],
    [{ sealed: false, message: 'no seal' }, 'Capsule verification: no seal, so nothing was verified.'],
    [{ sealed: true, configured: false, message: 'no key' }, 'Capsule verification: sealed, but not verifiable here.'],
  ])('announces the verdict of %o', async (answer, verdict) => {
    verifyCapsule(answer);
    await waitFor(() => expect(said()).toContain(verdict));
  });

  it('announces a refusal as an alert, and no verdict', async () => {
    calls.capsuleVerify.mockRejectedValue(new Error('forbidden'));
    render(<CapsuleVerifyPanel runIds={[]} />);
    fireEvent.change(screen.getByRole('combobox', { name: 'Run ID' }), { target: { value: 'run_a' } });
    fireEvent.click(screen.getByRole('button', { name: 'Verify capsule' }));
    expect((await screen.findByRole('alert')).textContent).toContain('forbidden');
    expect(said()).not.toMatch(/passed|finished/);
  });
});

it('announces an inconsistent Merkle log', async () => {
  calls.sealLogVerify.mockResolvedValue({ consistent: false, entry_count: 3 });
  render(<MerkleLogVerifyPanel runIds={[]} />);
  fireEvent.click(screen.getByRole('button', { name: 'Verify log integrity' }));
  await waitFor(() => expect(said()).toContain('Merkle log verification: the log is inconsistent.'));
});
