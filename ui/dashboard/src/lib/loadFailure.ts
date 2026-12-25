/**
 * The words for a read that did not succeed, shared by `LoadError` and `LoadFailedNotice`.
 *
 * A view holds either the error itself or the sentence a hook made of it (`refusalText`,
 * `readFailureText`, `runLookupMessage`). Both must read the same: a refusal is an answer, not a failed load.
 * Imports nothing, so it works where a test replaces `api.ts`.
 */
export type LoadFailureKind = 'denied' | 'absent' | 'error';

const DENIED_TEXT = /^(Access refused \(|Refused by the server \(|the server refused access )/;
const ABSENT_TEXT = /^Not available on this server \(/;

export function loadFailureReason(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function loadFailureKind(error: unknown): LoadFailureKind {
  const status = (error as { status?: unknown } | null)?.status;
  const reason = loadFailureReason(error);
  if (status === 401 || status === 403 || DENIED_TEXT.test(reason)) return 'denied';
  if (status === 404 || status === 501 || ABSENT_TEXT.test(reason)) return 'absent';
  return 'error';
}

/** `stale`: an earlier read succeeded and its data is still on screen. */
export function loadFailureHeadline(what: string, error: unknown, stale = false): string {
  const kind = loadFailureKind(error);
  if (kind === 'denied') return `Refused: ${what}`;
  if (stale) return `Stale: could not refresh ${what}`;
  return kind === 'absent' ? `Not available on this server: ${what}` : `Could not load ${what}`;
}
