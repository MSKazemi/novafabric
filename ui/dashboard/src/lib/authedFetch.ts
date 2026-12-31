/**
 * `fetch()` for a caller that reads the raw `Response` instead of using a method
 * of lib/api.ts: the credential goes in the header, and a 401 gets the shared
 * answer. The session ends when the server refuses the credential itself, and
 * stays when it refused only this route.
 *
 * Every other status, and a network failure, is the caller's to handle. Only
 * lib/api.ts, lib/browserSession.ts and this file call `sendRequest()`, which
 * holds the one `fetch()` (tests/unit/authed-fetch.test.ts scans for others).
 */
import { sendRequest } from './sendRequest';
import { getConnection, refused401, ServeApiError } from './api';
import { withBearer } from './bearer';

export async function authedFetch(path: string, init?: RequestInit): Promise<Response> {
  const { token, base } = getConnection();
  if (!token) throw new ServeApiError(401, 'no token configured — connect first');
  const res = await sendRequest(`${base}${path}`, withBearer(token, init));
  if (res.status === 401) throw await refused401(token, base);
  return res;
}
