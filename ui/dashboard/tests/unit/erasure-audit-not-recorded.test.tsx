/**
 * An erasure answered `audit_recorded: false` looked like any other: the key could be
 * destroyed with no audit record of it, and the console said nothing.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const calls = vi.hoisted(() => ({ piiErase: vi.fn(), erasureRequest: vi.fn() }));
vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return { ...real, api: { ...real.api, ...calls } };
});

import { ServeApiError } from '@/lib/api';
import PiiErasePanel from '@/components/dashboard/tabs/compliance/PiiErasePanel';
import GdprErasurePanel from '@/components/dashboard/tabs/compliance/GdprErasurePanel';

beforeEach(() => { calls.piiErase.mockReset(); calls.erasureRequest.mockReset(); });

const HELD = new ServeApiError(409, 'a legal hold keeps the key', undefined, {
  ok: false, error: 'legal_hold_active', audit_recorded: false,
});

function erase(field: string, open: string, confirm: string) {
  fireEvent.change(screen.getByRole('combobox', { name: field }), { target: { value: 'subject_a' } });
  fireEvent.click(screen.getByRole('button', { name: open }));
  fireEvent.click(screen.getByRole('button', { name: confirm }));
}

const warned = () => screen.queryAllByRole('alert').map((n) => n.textContent).join(' ');

describe('erasure with DEK crypto-shredding', () => {
  const answer = { ok: true, subject_id: 'subject_a', erased: true, receipt: {}, note: '' };
  const run = () => {
    render(<PiiErasePanel runIds={[]} />);
    erase('Subject ID', 'Erase DEK…', 'Erase DEK');
  };

  it('warns that the erasure of a destroyed key has no audit record', async () => {
    calls.piiErase.mockResolvedValue({ ...answer, audit_recorded: false });
    run();
    await waitFor(() => expect(warned()).toContain('The audit record of this erasure was not written. Do not repeat the erasure'));
  });

  it('warns for a deferred erasure, whose receipt is then its only record', async () => {
    calls.piiErase.mockResolvedValue({ ...answer, erased: false, audit_recorded: false });
    run();
    await waitFor(() => expect(warned()).toContain('The audit record of this request was not written. Its receipt is the only record'));
  });

  it('warns when the refusal of a held erasure has no audit record', async () => {
    calls.piiErase.mockRejectedValue(HELD);
    run();
    await waitFor(() => expect(warned()).toContain('The audit record of this refused request was not written, and nothing was erased'));
    expect(warned()).toContain('a legal hold keeps the key');
    // A refusal shows no receipt, so the warning names none.
    expect(warned()).not.toContain('receipt');
  });

  it('says nothing of the audit log when the record was written', async () => {
    calls.piiErase.mockResolvedValue({ ...answer, audit_recorded: true });
    run();
    await screen.findByText('Erased immediately');
    expect(warned()).not.toContain('audit record');
  });
});

describe('GDPR erasure request', () => {
  const run = () => {
    render(<GdprErasurePanel runIds={[]} />);
    erase('Subject ID (or Run ID)', 'Erase now…', 'Erase now');
  };

  it('warns that the request has no dashboard audit record', async () => {
    calls.erasureRequest.mockResolvedValue({ request: { state: 'COMPLETED' }, erased: true, cap003_enabled: false, audit_recorded: false });
    run();
    await waitFor(() => expect(warned()).toContain('The audit record of this request was not written. Do not repeat it'));
  });

  // A HELD, DEFERRED or FAILED request is final: "do not repeat it" would leave the data for good.
  const sendAgain = 'Nothing was erased, and nothing runs this request again: send it again';

  it.each([
    ['held', HELD],
    ['failed', new ServeApiError(500, 'the request failed', undefined, { error: 'erasure_failed', audit_recorded: false })],
  ])('says to send a %s request again', async (_state, refusal) => {
    calls.erasureRequest.mockRejectedValue(refusal);
    run();
    await waitFor(() => expect(warned()).toContain(sendAgain));
    expect(warned()).not.toContain('Do not repeat');
  });

  it('says to send a deferred request again', async () => {
    calls.erasureRequest.mockResolvedValue({ request: { state: 'DEFERRED' }, erased: false, cap003_enabled: false, audit_recorded: false });
    run();
    await waitFor(() => expect(warned()).toContain(sendAgain));
    expect(warned()).not.toContain('Do not repeat');
  });

  it('does not say a request was queued where the server cannot shred keys', async () => {
    calls.erasureRequest.mockRejectedValue(new ServeApiError(409, 'crypto shredding is unavailable', undefined, {
      error: 'crypto_shred_unavailable', audit_recorded: false,
    }));
    run();
    await waitFor(() => expect(warned()).toContain('The audit record of this refused request was not written. Nothing was queued or erased'));
    expect(warned()).not.toContain('queue below');
  });
});
