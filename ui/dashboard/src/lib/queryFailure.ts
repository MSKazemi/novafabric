/**
 * Reads of the query index: `POST /api/query`, `/api/filter/*` and a widget's data.
 *
 * A server that has not indexed all its runs yet answers 503 with `Retry-After` and
 * `indexing: { done, total }`, and goes on indexing by itself. The read is then asked
 * again, a bounded number of times, and the user sees how far the server is.
 */
import { askWhenFree } from './askWhenFree';
import { readFailureText } from './capabilityState';

export interface IndexingProgress {
  done: number;
  total: number;
}

/** Pure: how far the index is, when *e* is a refusal for that reason. */
export function indexingOf(e: unknown): IndexingProgress | null {
  const body = (e as { body?: unknown } | null)?.body;
  const found = (body as { indexing?: Partial<IndexingProgress> } | null | undefined)?.indexing;
  return typeof found?.done === 'number' && typeof found.total === 'number'
    ? { done: found.done, total: found.total }
    : null;
}

const count = (n: number) => n.toLocaleString('en-US');

/** Pure: the line shown between two attempts. */
export function waitingText(e: unknown): string {
  const at = indexingOf(e);
  return at
    ? `Indexing ${count(at.done)} of ${count(at.total)} runs, retrying…`
    : 'The server is busy, retrying…';
}

/** Run *ask* until the index is ready; *onWaiting* gets the line to show, null at the end. */
export async function askIndexed<T>(
  ask: () => Promise<T>,
  stillWanted: () => boolean,
  onWaiting: (text: string | null) => void,
): Promise<T> {
  try {
    return await askWhenFree(ask, stillWanted, e => { if (stillWanted()) onWaiting(waitingText(e)); });
  } finally {
    if (stillWanted()) onWaiting(null);
  }
}

/** Pure: the words for a failed read, never the text of a browser or parser error. */
export function queryFailureText(e: unknown): string {
  const at = indexingOf(e);
  if (at) {
    return `The server is still indexing its runs (${count(at.done)} of ${count(at.total)}). Try again in a few minutes.`;
  }
  const status = (e as { status?: unknown } | null)?.status;
  if (typeof status !== 'number') {
    return 'No answer from the server. Check that it is running and that you are connected, then try again.';
  }
  const message = readFailureText(e);
  // The framework's own validation errors are a JSON list, not a sentence.
  if (status === 422 && /^[[{]/.test(message)) {
    return 'The server did not accept this query. Check its fields and values.';
  }
  return status >= 500 && status !== 501 && status !== 503
    ? `The server could not answer (HTTP ${status}): ${message}`
    : message;
}
