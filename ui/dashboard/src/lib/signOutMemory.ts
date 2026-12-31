/**
 * What this browser remembers of the work done while signed in, and when it forgets it.
 *
 * - Recent inputs of the compliance forms (data-subject, incident and deployment ids)
 *   name people: they stay in this page's memory, never in web storage, and are gone
 *   on a reload or when the sign-in ends, however it ends.
 * - The resume list, the evidence cart and the last compared pair hold run and asset
 *   names, and the program of a run, never its arguments. Disconnect removes them. A session that merely ran out leaves them,
 *   so that the same person can go on after signing in again.
 *
 * Interface settings and saved views are the user's own and are kept.
 */
import { forgetDiffPair } from './diffUrlState';
import { clearEvidenceCart } from './evidenceCart';

export const RESUME_KEY = 'novafabric.resume-items.v2';

/** Where earlier versions stored recent inputs, and a resume list with command lines. */
const STORED_INPUT_KEYS = [
  'nova-pii-subjects',
  'nova-erasure-subjects',
  'nova-subject-proof-ids',
  'nova-incident-ids',
  'nova-deployment-ids',
  'novafabric.resume-items',
];

const recentInputs = new Map<string, string[]>();
let signIn = 0;

/**
 * Changes when a sign-in ends. An answer that arrives later compares it with the value
 * from when it was asked for, and is then not remembered for the next person.
 */
export function currentSignIn(): number {
  return signIn;
}

export function recallInputs(field: string): string[] {
  return recentInputs.get(field) ?? [];
}

export function rememberInput(field: string, value: string, max: number): string[] {
  const next = [value, ...recallInputs(field).filter((v) => v !== value)].slice(0, max);
  recentInputs.set(field, next);
  return next;
}

/** When a sign-in ends, however it ends. */
export function forgetInputs(): void {
  signIn += 1;
  recentInputs.clear();
}

/** Remove the recent inputs an earlier version left in storage. */
export function dropStoredInputs(): void {
  try {
    for (const key of STORED_INPUT_KEYS) localStorage.removeItem(key);
  } catch { /* storage unavailable: there is nothing to remove */ }
}

/** On Disconnect: leave nothing of this sign-in's work for the next person. */
export function forgetWork(): void {
  forgetInputs();
  dropStoredInputs();
  forgetDiffPair();
  clearEvidenceCart();
  try { localStorage.removeItem(RESUME_KEY); } catch { /* storage unavailable */ }
}
