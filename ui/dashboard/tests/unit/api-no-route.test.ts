/**
 * A request the server has no route for (an older or newer release) is answered with the
 * framework's bare "Not Found" or "Method Not Allowed". Shown as it is, that reads as "your
 * run does not exist". A route that names what it did not find keeps its own words.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';

import { api, setConnection } from '@/lib/api';
import { NO_ROUTE_MESSAGE } from '@/lib/bodyMessage';
import { fetchExportKinds } from '@/components/dashboard/compliance/exportApi';

function answer(status: number, body: unknown): void {
  setConnection('tok', 'http://127.0.0.1:4321');
  vi.stubGlobal('fetch', vi.fn(async () => new Response(
    JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } },
  )));
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

/** One call per way a request is sent. */
const CALLS: [string, () => Promise<unknown>][] = [
  ['a read', () => api.diff('a', 'b')],
  ['a write', () => api.issueToken('ci')],
  ['a delete', () => api.revokeToken('fp-1')],
  ['a download', () => api.exportDashboardDocument('dashboard', 'd1')],
  ['the export registry', () => fetchExportKinds()],
];

describe.each(CALLS)('%s', (_name, call) => {
  it.each([[404, 'Not Found'], [405, 'Method Not Allowed']])(
    'says the server has no such route on a bare %i', async (status, detail) => {
      answer(status, { detail });
      await expect(call()).rejects.toMatchObject({ status, message: NO_ROUTE_MESSAGE });
    },
  );

  it('keeps the words of a route that did answer', async () => {
    answer(404, { detail: 'run a not found' });
    await expect(call()).rejects.toMatchObject({ status: 404, message: 'run a not found' });
    answer(403, { detail: 'requires the admin scope' });
    await expect(call()).rejects.toMatchObject({ status: 403, message: 'requires the admin scope' });
  });
});

it('the evidence cart, whose failure is a value, says the same', async () => {
  answer(404, { detail: 'Not Found' });
  const failure = await api.exportEvidenceCart([]);
  expect(failure).toMatchObject({ ok: false, status: 404, message: NO_ROUTE_MESSAGE });
});
