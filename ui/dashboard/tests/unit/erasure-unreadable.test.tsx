/**
 * What the server could not read is said in words, and never passes for an erasure:
 *   - a queue row in the state UNKNOWN may be a request in any state;
 *   - `unreadable` counts such rows, also those the list does not hold;
 *   - `unreadable_keys` counts keys that stay and may be further keys of the same subject;
 *   - `key_text_may_remain` says it of the destroyed key itself.
 */
import { fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { erasureStatus, erasureRequest, piiErase } = vi.hoisted(() => ({
  erasureStatus: vi.fn(), erasureRequest: vi.fn(), piiErase: vi.fn(),
}));
vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: { erasureStatus, erasureRequest, piiErase },
}));

import GdprErasurePanel from '@/components/dashboard/tabs/compliance/GdprErasurePanel';
import PiiErasePanel from '@/components/dashboard/tabs/compliance/PiiErasePanel';
import { ServeApiError } from '@/lib/api';

const row = (state: string, more: Record<string, unknown> = {}) => ({
  request_id: `01-${state}`, subject_sha256: 'ab'.repeat(32), state, reason: 'gdpr_art_17',
  requested_at: '2026-12-01T10:00:00+00:00', requested_by: 'fp', executed_at: null, capsule_ids: ['c1', 'c2'],
  receipt: null, receipt_sha256: null, error_class: null, error_detail: null, ...more,
});
/** As `UnreadableErasureRequest.api_view` sends it: null is "not known". */
const unknown = (more: Record<string, unknown> = {}) =>
  Object.fromEntries(Object.keys(row('UNKNOWN')).map((k) => [k, k === 'state' ? 'UNKNOWN' : more[k] ?? null]));

beforeEach(() => {
  for (const mock of [erasureStatus, erasureRequest, piiErase]) mock.mockReset();
});

const KEY_TEXT = 'the text of the key may still be in its files. Stop every program that uses this home';

async function check(answer: Record<string, unknown>) {
  erasureStatus.mockResolvedValue({ cap003_enabled: false, crypto_shred_available: true, ...answer });
  const view = render(<GdprErasurePanel runIds={[]} />);
  fireEvent.click(screen.getByRole('button', { name: 'Check Status' }));
  await screen.findByText(/^Requests: /);
  return view;
}
const items = () => within(screen.getByRole('list', { name: 'Erasure requests' })).getAllByRole('listitem');

describe('the erasure queue', () => {
  it('shows each request in words, with no JSON and no subject from a receipt', async () => {
    const { container } = await check({
      unreadable: 0,
      requests: [
        row('COMPLETED', { receipt_sha256: 'cd'.repeat(32), receipt: { subject_id: 'user@example.com' }, executed_at: '2026-12-01T10:00:01+00:00' }),
        row('DEFERRED', { receipt: { earliest_erasure_at: '2027-06-01T00:00:00+00:00' } }),
        row('HELD', { receipt: { reason: 'active legal hold' } }),
        row('FAILED', { error_class: 'subject_not_found', error_detail: 'no key' }),
        row('PENDING'),
      ],
    });
    const [completed, deferred, held, failed, pending] = items();
    expect(completed).toHaveTextContent('The data key was destroyed');
    expect(completed).toHaveTextContent('cd'.repeat(32));
    expect(deferred).toHaveTextContent(/Not erased.*2027-06-01/);
    expect(held).toHaveTextContent(/Not erased.*legal hold/);
    expect(failed).toHaveTextContent(/did not complete.*subject_not_found.*no key/);
    expect(pending).toHaveTextContent(/Not finished/);
    expect(container.textContent).not.toMatch(/[{}]|"state"|user@example\.com|null/);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('says why a request is deferred, not only until when', async () => {
    const reason = 'capsule run-7 in /srv/capsules cannot be read. Repair what is named.';
    await check({
      unreadable: 0,
      requests: [row('DEFERRED', { receipt: { earliest_erasure_at: '2027-06-01T00:00:00+00:00', reason } })],
    });
    expect(items()[0]).toHaveTextContent(`Not erased: the key is kept. ${reason}`);
  });

  it('says that an UNKNOWN request may be in any state, not erased and not "null"', async () => {
    const { container } = await check({ unreadable: 1, requests: [unknown(), row('COMPLETED')] });
    const [damaged] = items();
    expect(damaged).toHaveTextContent('UNKNOWN');
    expect(damaged).toHaveTextContent('This record cannot be read. The request may be in any state, so it does not show that anything was erased or kept.');
    expect(damaged).toHaveTextContent('request id not readable');
    expect(damaged.textContent).not.toMatch(/null|destroyed|completed/i);
    expect(damaged.innerHTML).not.toContain('status-success');
    expect(screen.getByRole('alert')).toHaveTextContent('1 request in the queue cannot be read');
    expect(container.textContent).not.toContain('null');
  });

  it('counts the unreadable requests that the list does not hold', async () => {
    await check({ unreadable: 3, requests: [unknown({ request_id: '01-X' })] });
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('3 requests in the queue cannot be read');
    expect(alert).toHaveTextContent('2 of them are not in the list below');
    expect(items()[0]).toHaveTextContent('01-X');
  });

  it('a completed request with unreadable keys is not shown as a full erasure', async () => {
    await check({ unreadable: 0, requests: [row('COMPLETED', { receipt: { unreadable_keys: 2 } })] });
    const [completed] = items();
    expect(completed).toHaveTextContent('2 other keys in the key store have a subject that cannot be read');
    expect(completed.innerHTML).not.toContain('status-success');
  });

  it('a completed request whose key text may remain is not shown as a full erasure', async () => {
    await check({ unreadable: 0, requests: [
      row('COMPLETED', { receipt: { key_text_may_remain: true } }), row('COMPLETED', { receipt: {} }),
    ] });
    const [left, whole] = items();
    expect(left).toHaveTextContent(KEY_TEXT);
    expect(left.innerHTML).not.toContain('status-success');
    expect(whole).not.toHaveTextContent(KEY_TEXT);
    expect(whole.innerHTML).toContain('status-success');
  });

  it('a state this console does not know is not called erased', async () => {
    await check({ unreadable: 0, requests: [row('ARCHIVED')] });
    expect(items()[0]).toHaveTextContent('This console does not know this state');
    expect(items()[0].innerHTML).not.toContain('status-success');
  });

  it('says that a full page may not be the whole queue', async () => {
    await check({ unreadable: 0, requests: Array.from({ length: 200 }, () => row('FAILED')) });
    expect(screen.getByTestId('erasure-part')).toHaveTextContent('older ones may exist');
  });

  it('a check that fails removes the earlier answer', async () => {
    await check({ unreadable: 0, requests: [row('COMPLETED')] });
    erasureStatus.mockRejectedValue(new ServeApiError(403, 'scope read required'));
    fireEvent.click(screen.getByRole('button', { name: 'Check Status' }));
    expect(await screen.findByText(/scope read required/)).toBeInTheDocument();
    expect(screen.queryByRole('list', { name: 'Erasure requests' })).toBeNull();
    expect(screen.queryByText(/^Requests: /)).toBeNull();
  });
});

describe('an erasure after another one', () => {
  it('shows no result of the first one when the second fails', async () => {
    const erase = () => {
      fireEvent.click(screen.getByRole('button', { name: 'Erase now…' }));
      fireEvent.click(screen.getByRole('button', { name: 'Erase now' }));
    };
    erasureRequest.mockResolvedValueOnce({
      ok: true, erased: true, cap003_enabled: false, reattached: false,
      request: row('COMPLETED', { receipt_sha256: 'cd'.repeat(32) }),
    }).mockRejectedValueOnce(new ServeApiError(403, 'scope admin required'));
    const { container } = render(<GdprErasurePanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Subject ID (or Run ID)'), { target: { value: 's' } });
    erase();
    await screen.findByText(/COMPLETED/);
    fireEvent.change(screen.getByLabelText('Subject ID (or Run ID)'), { target: { value: 'other' } });
    erase();
    expect(await screen.findByText(/scope admin required/)).toBeInTheDocument();
    expect(container).not.toHaveTextContent('COMPLETED');
  });
});

describe('keys that stay after an erasure', () => {
  const KEYS = '1 other key in the key store has a subject that cannot be read';

  it('Erase now: says so, and does not colour COMPLETED as a success', async () => {
    erasureRequest.mockResolvedValue({
      ok: true, erased: true, cap003_enabled: false, reattached: false, unreadable_keys: 1,
      request: row('COMPLETED', { receipt_sha256: 'cd'.repeat(32) }),
    });
    render(<GdprErasurePanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Subject ID (or Run ID)'), { target: { value: 's' } });
    fireEvent.click(screen.getByRole('button', { name: 'Erase now…' }));
    fireEvent.click(screen.getByRole('button', { name: 'Erase now' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Erasure may be incomplete.');
    expect(alert).toHaveTextContent(KEYS);
    expect(alert).toHaveTextContent('text encrypted with it may still be readable');
    expect(screen.getByText('COMPLETED').className).not.toContain('status-success');
  });

  it('Erase DEK: says so, and not "Erased immediately"', async () => {
    piiErase.mockResolvedValue({ ok: true, erased: true, receipt: {}, unreadable_keys: 1 });
    render(<PiiErasePanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Subject ID'), { target: { value: 's' } });
    fireEvent.click(screen.getByRole('button', { name: 'Erase DEK…' }));
    fireEvent.click(screen.getByRole('button', { name: 'Erase DEK' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(KEYS);
    expect(screen.queryByText('Erased immediately')).toBeNull();
    expect(screen.getByText('Key destroyed, erasure may be incomplete')).toBeInTheDocument();
  });

  it('Erase now: says that the text of the key may remain', async () => {
    erasureRequest.mockResolvedValue({
      ok: true, erased: true, cap003_enabled: false, reattached: false, key_text_may_remain: true,
      request: row('COMPLETED', { receipt_sha256: 'cd'.repeat(32) }),
    });
    render(<GdprErasurePanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Subject ID (or Run ID)'), { target: { value: 's' } });
    fireEvent.click(screen.getByRole('button', { name: 'Erase now…' }));
    fireEvent.click(screen.getByRole('button', { name: 'Erase now' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Erasure may be incomplete.');
    expect(alert).toHaveTextContent(KEY_TEXT);
    expect(screen.getByText('COMPLETED').className).not.toContain('status-success');
  });

  it('Erase DEK: says that the text of the key may remain', async () => {
    piiErase.mockResolvedValue({ ok: true, erased: true, receipt: {}, key_text_may_remain: true });
    render(<PiiErasePanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Subject ID'), { target: { value: 's' } });
    fireEvent.click(screen.getByRole('button', { name: 'Erase DEK…' }));
    fireEvent.click(screen.getByRole('button', { name: 'Erase DEK' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(KEY_TEXT);
    expect(screen.queryByText('Erased immediately')).toBeNull();
    expect(screen.getByText('Key destroyed, erasure may be incomplete')).toBeInTheDocument();
  });

  it('stores that were not cleared stay the certain part of the notice', async () => {
    piiErase.mockResolvedValue({ ok: true, erased: true, receipt: {}, unreadable_keys: 1, not_erased: ['kuzudb-lineage'] });
    render(<PiiErasePanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Subject ID'), { target: { value: 's' } });
    fireEvent.click(screen.getByRole('button', { name: 'Erase DEK…' }));
    fireEvent.click(screen.getByRole('button', { name: 'Erase DEK' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Erasure is incomplete.');
    expect(alert).toHaveTextContent('kuzudb-lineage');
    expect(alert).toHaveTextContent(KEYS);
  });
});
