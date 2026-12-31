/**
 * Any recorded route can answer `audit_recorded: false`: the server acted, or refused, and
 * could not write its audit record. One warning says so for every request the console sends.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import AuditRecordBanner from '@/components/dashboard/AuditRecordBanner';
import { api, setConnection } from '@/lib/api';
import { authedFetch } from '@/lib/authedFetch';
import { endBrowserSession } from '@/lib/browserSession';
import { dismissLostRecords } from '@/lib/sendRequest';

const BASE = 'http://nova.test';

const serve = (status: number, body: unknown, type = 'application/json') =>
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(body), { status, headers: { 'content-type': type } })));
const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 10)); });

beforeEach(() => { dismissLostRecords(); setConnection('tok', BASE); });
afterEach(() => { vi.unstubAllGlobals(); });

/** One call for each way the console sends a request that changes something. */
const SENDERS: Array<[string, () => Promise<unknown>, string]> = [
  ['a posted action', () => api.lineageImport('/tmp/x'), 'POST /api/lineage/import'],
  ['a deletion', () => api.revokeToken('abc'), 'DELETE /api/admin/tokens/abc'],
  ['the evidence cart', () => api.exportEvidenceCart([]), 'POST /api/evidence/cart/export'],
  ['a raw response', () => authedFetch('/api/compliance/export/ropa', { method: 'POST' }), 'POST /api/compliance/export/ropa'],
  ['a sign-out', () => endBrowserSession(BASE, 'tok'), 'DELETE /api/session'],
];

describe.each(SENDERS)('%s', (_label, send, request) => {
  it.each([[200], [409]])('that is answered audit_recorded: false (HTTP %i) is warned about', async (status) => {
    serve(status, { ok: status === 200, audit_recorded: false });
    render(<AuditRecordBanner />);
    await act(async () => { await send().catch(() => {}); });
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(request));
    expect(screen.getByRole('alert')).toHaveTextContent('The audit record was not written');
  });

  it('that was recorded says nothing', async () => {
    serve(200, { ok: true });
    render(<AuditRecordBanner />);
    await act(async () => { await send().catch(() => {}); });
    await settle();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

it('leaves the answer for the caller to read', async () => {
  serve(200, { ok: true, imported: 3, audit_recorded: false });
  await expect(api.lineageImport('/tmp/x')).resolves.toMatchObject({ imported: 3 });
});

it('keeps a warning raised before the page showed it, until it is dismissed', async () => {
  serve(200, { audit_recorded: false });
  await api.lineageImport('/tmp/x');
  await api.lineageImport('/tmp/x');
  await settle();
  const { unmount } = render(<AuditRecordBanner />);
  expect(screen.getByRole('alert')).toHaveTextContent('POST /api/lineage/import (2 times)');
  unmount();
  render(<AuditRecordBanner />);
  fireEvent.click(screen.getByRole('button', { name: 'Dismiss the audit warning' }));
  expect(screen.queryByRole('alert')).toBeNull();
});

it('does not read a download or a read', async () => {
  serve(200, { audit_recorded: false }, 'application/zip');
  render(<AuditRecordBanner />);
  await authedFetch('/api/x', { method: 'POST' });
  serve(200, { audit_recorded: false });
  await authedFetch('/api/x');
  await settle();
  expect(screen.queryByRole('alert')).toBeNull();
});
