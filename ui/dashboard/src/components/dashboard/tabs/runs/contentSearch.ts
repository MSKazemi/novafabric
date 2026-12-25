/**
 * Search inside the stored text of runs (`nova search <text>`, experimental, ADR-0204):
 * the pure parts. What the form sends, the command line of the same search, the pieces of
 * a snippet, and what a failed search is. No request is made here.
 */
import type { ContentMatch } from '../../../../lib/api';
import { novaCommand, orPlaceholder } from '../../../../lib/shell';

/** The limit `nova search` uses when none is given. */
export const DEFAULT_LIMIT = 20;
/** The most runs one content search answers (`limit` of `GET /api/runs/search`). */
export const MAX_LIMIT = 200;

/** The form, as the person filled it. Dates are `YYYY-MM-DD` or empty. */
export interface SearchForm {
  text: string;
  limit: number;
  since: string;
  until: string;
  status: string;
}

export const EMPTY_FORM: SearchForm = { text: '', limit: DEFAULT_LIMIT, since: '', until: '', status: '' };

/** A day given as the end of a range covers the whole day, as in the run list's filter. */
function endOfDay(until: string): string {
  return /^\d{4}-\d{2}-\d{2}$/.test(until) ? `${until}T23:59:59.999999` : until;
}

/** A limit the server accepts, whatever was typed. */
export function boundedLimit(limit: number): number {
  if (!Number.isFinite(limit)) return DEFAULT_LIMIT;
  return Math.min(MAX_LIMIT, Math.max(1, Math.trunc(limit)));
}

/** What the request carries: the text, the limit, and only the filters that were set. */
export function searchQuery(form: SearchForm): { q: string; limit: number; status?: string; since?: string; until?: string } {
  return {
    q: form.text.trim(),
    limit: boundedLimit(form.limit),
    ...(form.status ? { status: form.status } : {}),
    ...(form.since ? { since: form.since } : {}),
    ...(form.until ? { until: endOfDay(form.until) } : {}),
  };
}

/** The same search in a terminal. */
export function searchCommand(form: SearchForm): string {
  const q = searchQuery(form);
  return novaCommand('nova search', {
    args: [orPlaceholder(q.q, 'text')],
    options: [
      q.limit !== DEFAULT_LIMIT && ['--limit', String(q.limit)],
      q.since !== undefined && ['--since', q.since],
      q.until !== undefined && ['--until', q.until],
      q.status !== undefined && ['--status', q.status],
    ],
  });
}

/** Where a match is: stream, record, and the line when the server names one. */
export function matchLocation(m: ContentMatch): string {
  return `${m.stream}:${m.ref}${m.line_no === null || m.line_no === undefined ? '' : `:${m.line_no}`}`;
}

export interface SnippetPart {
  text: string;
  /** The text stood between the server's markers: it is what matched. */
  hit: boolean;
}

/**
 * A snippet cut at the markers the server names (`snippet_markers`). The markers are
 * taken out; a marker without its pair stays in the text. The result is text to show as
 * text: nothing here reads the snippet as markup.
 */
export function snippetParts(snippet: string, markers: readonly string[] | undefined): SnippetPart[] {
  const [open, close] = markers ?? [];
  if (!open || !close) return [{ text: snippet, hit: false }];
  const parts: SnippetPart[] = [];
  let rest = snippet;
  for (;;) {
    const start = rest.indexOf(open);
    const end = start < 0 ? -1 : rest.indexOf(close, start + open.length);
    if (start < 0 || end < 0) break;
    if (start > 0) parts.push({ text: rest.slice(0, start), hit: false });
    parts.push({ text: rest.slice(start + open.length, end), hit: true });
    rest = rest.slice(end + close.length);
  }
  if (rest) parts.push({ text: rest, hit: false });
  return parts.length ? parts : [{ text: snippet, hit: false }];
}

export type FailureKind = 'query' | 'no-index' | 'refused' | 'failed';

export interface SearchFailure {
  kind: FailureKind;
  text: string;
}

/** What a failed search is. None of them is "no match". */
export function failureOf(e: unknown): SearchFailure {
  const message = e instanceof Error ? e.message : String(e);
  const status = (e as { status?: unknown } | null)?.status;
  if (status === 400 || status === 422) return { kind: 'query', text: `The server refused this query: ${message}.` };
  if (status === 501) {
    return {
      kind: 'no-index',
      text: `This server cannot search the text of runs: its SQLite has no full-text index (${message}). The list of runs and its search by id are not affected.`,
    };
  }
  if (status === 401 || status === 403) return { kind: 'refused', text: `This token may not search the text of runs (${message}).` };
  return { kind: 'failed', text: `The search failed: ${message}. Nothing is shown, and that does not mean the text is absent.` };
}
