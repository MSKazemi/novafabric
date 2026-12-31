/**
 * The one `fetch()` of the console (tests/unit/authed-fetch.test.ts). Every recorded route
 * can be answered `audit_recorded: false`: the server acted, or refused, and could not write
 * its audit record. It is read off each answer here, so a new route needs nothing of its
 * own to be warned about. No GET says it (tests/serve/test_every_mutation_is_audited.py).
 */
export interface LostRecord {
  /** Method and path, never the query or the body. */
  request: string;
  times: number;
}

const KEPT = 20;
let lost: readonly LostRecord[] = [];
const watchers = new Set<() => void>();

function change(next: readonly LostRecord[]) {
  lost = next;
  watchers.forEach((told) => told());
}

/** Kept here until dismissed, so that one raised before the page is up is still shown. */
export const lostRecords = () => lost;
export const dismissLostRecords = () => change([]);
export function watchLostRecords(told: () => void) {
  watchers.add(told);
  return () => { watchers.delete(told); };
}

function note(request: string) {
  change(lost.some((l) => l.request === request)
    ? lost.map((l) => (l.request === request ? { request, times: l.times + 1 } : l))
    : [...lost, { request, times: 1 }].slice(-KEPT));
}

export async function sendRequest(url: string, init?: RequestInit): Promise<Response> {
  const res = await fetch(url, init);
  const method = (init?.method ?? 'GET').toUpperCase();
  // A download has no such field and is left unread.
  if (method !== 'GET' && res.headers?.get('content-type')?.includes('json')) {
    // A copy, so that the caller still reads the answer. One that cannot be read says nothing.
    void res.clone().json().then((body: { audit_recorded?: unknown } | null) => {
      if (body?.audit_recorded === false) note(`${method} ${new URL(url, window.location.href).pathname}`);
    }).catch(() => {});
  }
  return res;
}
