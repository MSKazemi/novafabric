/** A refusal that names a wait (`Retry-After`) keeps it on the error (issue #270). */
import { afterEach, describe, expect, it, vi } from 'vitest';

import { api, setConnection } from '@/lib/api';

function refuse(status: number, headers: Record<string, string>): void {
  setConnection('tok', 'http://127.0.0.1:4321');
  vi.stubGlobal('fetch', vi.fn(async () => new Response(
    JSON.stringify({ detail: 'busy' }),
    { status, headers: { 'content-type': 'application/json', ...headers } },
  )));
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('Retry-After on a refused request', () => {
  it('is read as whole seconds', async () => {
    refuse(503, { 'retry-after': '5' });
    await expect(api.diff('a', 'b')).rejects.toMatchObject({ status: 503, message: 'busy', retryAfterS: 5 });
  });

  it.each<Record<string, string>>([{}, { 'retry-after': 'Fri, 18 Dec 2026 10:00:00 GMT' }, { 'retry-after': '' }])(
    'is left unset when the server names no number of seconds: %o',
    async headers => {
      refuse(503, headers);
      const error = await api.diff('a', 'b').then(() => null, (e: unknown) => e);
      expect(error).toMatchObject({ status: 503 });
      expect((error as { retryAfterS?: number }).retryAfterS).toBeUndefined();
    },
  );
});
