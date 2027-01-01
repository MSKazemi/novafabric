/**
 * A verification answered below its button and said nothing to a screen reader, so an
 * invalid signature, an inconsistent log or a partial check passed in silence.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const calls = vi.hoisted(() => ({
  capsuleVerify: vi.fn(), sealLogVerify: vi.fn(), piiErase: vi.fn(), erasureRequest: vi.fn(),
  assureRun: vi.fn(), scanSecrets: vi.fn(),
}));
vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return { ...real, api: { ...real.api, ...calls } };
});

import CapsuleVerifyPanel from '@/components/dashboard/tabs/seal/CapsuleVerifyPanel';
import MerkleLogVerifyPanel from '@/components/dashboard/tabs/seal/MerkleLogVerifyPanel';
import PiiErasePanel from '@/components/dashboard/tabs/compliance/PiiErasePanel';
import GdprErasurePanel from '@/components/dashboard/tabs/compliance/GdprErasurePanel';
import AssurancePanel from '@/components/dashboard/tabs/compliance/AssurancePanel';
import { ScanSecretsPanel } from '@/components/dashboard/tabs/runs/ParityPanels';

const said = () => screen.getAllByRole('status').map((n) => n.textContent).join('');

function verifyCapsule(answer: Record<string, unknown>) {
  calls.capsuleVerify.mockResolvedValue(answer);
  render(<CapsuleVerifyPanel runIds={[]} />);
  fireEvent.change(screen.getByRole('combobox', { name: 'Run ID' }), { target: { value: 'run_a' } });
  fireEvent.click(screen.getByRole('button', { name: 'Verify capsule' }));
}

beforeEach(() => { for (const call of Object.values(calls)) call.mockReset(); });

const SEALED = { sealed: true, configured: true, signature_ok: true, timestamp_ok: true, valid: true };

describe('capsule verification', () => {
  it.each([
    [{ ...SEALED }, 'Capsule verification passed.'],
    [{ ...SEALED, signature_ok: false, valid: false }, 'Capsule verification failed.'],
    [{ ...SEALED, timestamp_trust: 'unanchored' }, 'Capsule verification passed, but the timestamp is not anchored.'],
    [{ sealed: false, tampered: true, message: 'files changed' }, 'Capsule verification failed.'],
    [{ sealed: false, message: 'no seal' }, 'Capsule verification: no seal, so nothing was verified.'],
    [{ sealed: true, configured: false, message: 'no key' }, 'Capsule verification: sealed, but not verifiable here.'],
    [{ ...SEALED, timestamp_ok: null }, 'Capsule verification passed, but the timestamp was not checked.'],
    [{ ...SEALED, log_inclusion: 'not-checked' }, 'Capsule verification passed, but the Merkle log inclusion was not checked.'],
    [{ ...SEALED, identity_trust: 'self-asserted' }, 'Capsule verification passed, but the signer is self-asserted.'],
    [{ ...SEALED, identity_trust: 'local-ca-pinned' }, 'Capsule verification passed, but the signer is only the local seal CA.'],
    [{ ...SEALED, identity_trust: 'ca-anchored' }, 'Capsule verification passed.'],
  ])('announces the verdict of %o', async (answer, verdict) => {
    verifyCapsule(answer);
    await waitFor(() => expect(said()).toContain(verdict));
  });

  it('shows that a self-asserted signer is not anchored, and calls nothing trusted', async () => {
    verifyCapsule({ ...SEALED, identity_trust: 'self-asserted' });
    expect(await screen.findByText(/Signer not anchored/)).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/\btrusted signer\b|legally compliant/i);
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

it('does not call an empty Merkle log consistent', async () => {
  calls.sealLogVerify.mockResolvedValue({ consistent: true, entry_count: 0 });
  render(<MerkleLogVerifyPanel runIds={[]} />);
  fireEvent.click(screen.getByRole('button', { name: 'Verify log integrity' }));
  await waitFor(() => expect(said()).toContain('Merkle log verification: the log is empty, nothing was checked.'));
  expect(screen.queryByText(/Log consistent/)).toBeNull();
});

const ERASED = { ok: true, subject_id: 'subject_a', erased: true, receipt: {}, note: '' };

function type(name: string, value: string) {
  fireEvent.change(screen.getByRole('combobox', { name }), { target: { value } });
}

/** The verdict is said, and nothing on the page claims a plain finish. */
async function expectVerdict(verdict: string, operation: string) {
  await waitFor(() => expect(said()).toContain(verdict));
  expect(said()).not.toContain(`${operation}: finished.`);
}

describe('erasure with DEK crypto-shredding', () => {
  function erase(answer: Record<string, unknown>) {
    calls.piiErase.mockResolvedValue(answer);
    render(<PiiErasePanel runIds={[]} />);
    type('Subject ID', 'subject_a');
    fireEvent.click(screen.getByRole('button', { name: 'Erase DEK…' }));
    fireEvent.click(screen.getByRole('button', { name: 'Erase DEK' }));
  }

  it.each([
    [{ ...ERASED, erased: false }, 'Erasure: deferred, nothing is erased yet.'],
    [{ ...ERASED, not_erased: ['search index'] }, 'Erasure: the key is destroyed, but the erasure is partial.'],
    [{ ...ERASED, unreadable_keys: 1 }, 'Erasure: the key is destroyed, but the erasure may be partial.'],
    [{ ...ERASED, key_text_may_remain: true }, 'Erasure: the key is destroyed, but the erasure may be partial.'],
    [{ ...ERASED, key_copies_may_remain: 2 }, 'Erasure: the key is destroyed, but the erasure may be partial.'],
    [{ ok: false, error: 'no DEK found' }, 'Erasure: no key is registered for this subject, so nothing was erased.'],
  ])('does not call %o finished', async (answer, verdict) => {
    erase(answer);
    await expectVerdict(verdict, 'Erasure');
  });

  it('says a whole erasure finished', async () => {
    erase(ERASED);
    await waitFor(() => expect(said()).toContain('Erasure: finished.'));
  });

  it('shows the copies that may remain when no key is registered', async () => {
    erase({ ok: false, error: 'no DEK found', key_copies_may_remain: 2, note: 'Two files may hold a copy.' });
    await waitFor(() => expect(screen.getByText(/Two files may hold a copy\./)).toBeTruthy());
  });
});

it('does not call a GDPR erasure finished while copies of the key may remain', async () => {
  calls.erasureRequest.mockResolvedValue({
    request: { state: 'COMPLETED' }, erased: true, cap003_enabled: false, key_copies_may_remain: 1,
  });
  render(<GdprErasurePanel runIds={[]} />);
  type('Subject ID (or Run ID)', 'subject_a');
  fireEvent.click(screen.getByRole('button', { name: 'Erase now…' }));
  fireEvent.click(screen.getByRole('button', { name: 'Erase now' }));
  await expectVerdict('Erasure: finished, but not everything was erased.', 'Erasure');
});

describe('assurance checks', () => {
  it.each([
    [{ overall_status: 'FAIL', fail_count: 1 }, 'Assurance checks: FAIL.'],
    [{ overall_status: 'WARN', warn_count: 1 }, 'Assurance checks: WARN.'],
    [{ overall_status: 'PASS', pass_count: 2, skip_count: 1 }, 'Assurance checks: PASS · 2 of 3 assessed.'],
    [{ overall_status: 'PASS', skip_count: 3 }, 'Assurance checks: Nothing assessed.'],
    [{ overall_status: 'PASS', pass_count: 1, integrity: 'digest_mismatch' }, 'Assurance checks: PASS. Integrity: FAIL — the capsule differs from what was sealed.'],
    [{ ok: false, error: 'Capsule not found' }, 'Assurance checks: not run. Capsule not found.'],
  ])('announces the verdict of %o', async (answer, verdict) => {
    calls.assureRun.mockResolvedValue({ ok: true, results: [], ...answer });
    render(<AssurancePanel runIds={[]} />);
    type('Run ID', 'run_a');
    fireEvent.click(screen.getByRole('button', { name: 'Run Assurance Checks' }));
    await expectVerdict(verdict, 'Assurance checks');
  });
});

describe('secret scan', () => {
  const scan = { ok: true, run_id: 'run_a', findings_count: { total: 0 }, findings: [], fail_on: null, triggered: false, triggered_count: 0 };

  it.each([
    [{ findings_count: { total: 3 }, fail_on: 'high', triggered: true, triggered_count: 2 }, 'Secret scan: FAIL, 3 findings, 2 at or above high.'],
    [{ fail_on: 'high', triggered: true }, 'Secret scan: FAIL, the seal does not vouch for everything it read.'],
    [{ findings_count: { total: 1 } }, 'Secret scan: 1 finding.'],
    [{ tampered_files: ['a'] }, 'Secret scan: no findings, but the seal does not cover everything.'],
    [{ fail_on: 'high' }, 'Secret scan: PASS, no findings.'],
  ])('announces the verdict of %o', async (answer, verdict) => {
    calls.scanSecrets.mockResolvedValue({ ...scan, ...answer });
    render(<ScanSecretsPanel runIds={[]} />);
    type('Run ID', 'run_a');
    fireEvent.click(screen.getByRole('button', { name: 'Scan' }));
    await expectVerdict(verdict, 'Secret scan');
  });
});
