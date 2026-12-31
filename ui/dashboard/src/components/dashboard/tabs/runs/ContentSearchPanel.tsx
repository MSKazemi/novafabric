/**
 * "Search inside runs": the stored text of runs, searched as `nova search <text>` does
 * (`GET /api/runs/search?scope=content`, experimental, ADR-0204).
 *
 * Nothing is sent before the person submits. A snippet is shown as text, with the matched
 * words in <mark>. A cut list, a run with more matches, partly indexed runs and a failed
 * seal check are each said in words. A failed search is never shown as "no match". The
 * searched text is kept out of the address bar: it can be sensitive.
 */
import { useEffect, useId, useRef, useState, type FormEvent, type MouseEvent } from 'react';
import { api, type ContentSearchItem, type ContentSearchPage } from '../../../../lib/api';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import CopyButton from '../../../ui/CopyButton';
import EmptyState from '../../../ui/EmptyState';
import { Button } from '../../../ui/primitives';
import Drawer from '../../../ui/primitives/Drawer';
import { formatAt, runHref } from '../../triage/TriagePanel';
import {
  boundedLimit,
  DEFAULT_LIMIT,
  EMPTY_FORM,
  failureOf,
  matchLocation,
  MAX_LIMIT,
  searchCommand,
  searchQuery,
  snippetParts,
  type SearchFailure,
  type SearchForm,
} from './contentSearch';
import SealInvalidBadge from './SealInvalidBadge';
import PartNotice from '../../../ui/PartNotice';

/** What one search gave, and for which form it was. */
export type SearchOutcome =
  | { state: 'answer'; asked: SearchForm; page: ContentSearchPage }
  | { state: 'failure'; asked: SearchForm; failure: SearchFailure };

/** The panel's form and last outcome, kept by the entry while the panel is closed. */
export interface SearchSession {
  form: SearchForm;
  outcome: SearchOutcome | null;
}

export interface ContentSearchPanelProps {
  session: SearchSession | null;
  onSession: (session: SearchSession) => void;
  onClose: () => void;
  onOpenRun: (runId: string) => void;
}

const STATUSES = ['running', 'success', 'failure', 'partial', 'error', 'aborted'];
const fieldClass = `${FIELD_EDGE} rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 text-xs text-[var(--color-text)] focus:outline-none focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-[var(--color-accent)]`;
const labelClass = 'block text-[11px] font-medium text-[var(--color-text-muted)] mb-1';

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

function Result({ item, markers, onOpenRun }: {
  item: ContentSearchItem;
  markers: readonly string[] | undefined;
  onOpenRun: (runId: string) => void;
}) {
  const open = (e: MouseEvent<HTMLAnchorElement>) => {
    // A click with a modifier key or another button is the browser's: a new tab or window.
    if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    onOpenRun(item.run_id);
  };
  return (
    <li className="rounded border border-[var(--color-border)] bg-[var(--color-bg-raised)] px-3 py-2 space-y-2">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <a
          href={runHref(item.run_id)}
          onClick={open}
          aria-label={`Open run ${item.run_id}`}
          className="font-mono text-xs text-[var(--color-accent)] underline underline-offset-2 hover:no-underline focus-visible:outline focus-visible:outline-2 [overflow-wrap:anywhere]"
        >
          {item.run_id}
        </a>
        <span className="text-[11px] font-mono text-[var(--color-text-muted)]">
          {item.created_at ? formatAt(item.created_at) : 'time not recorded'}
        </span>
        <span className="text-[11px] text-[var(--color-text-muted)]">{item.status || 'status not recorded'}</span>
        {item.seal_invalid && <SealInvalidBadge />}
      </div>
      <ul className="space-y-1.5">
        {item.matches.map((m, at) => (
          <li key={`${m.stream}-${m.ref}-${m.line_no ?? 'x'}-${at}`}>
            <p className="text-[11px] font-mono text-[var(--color-text-faint)] [overflow-wrap:anywhere]">{matchLocation(m)}</p>
            <p className="text-xs font-mono text-[var(--color-text)] whitespace-pre-wrap [overflow-wrap:anywhere]">
              {snippetParts(m.snippet, markers).map((part, i) => (
                part.hit
                  ? <mark key={i} className="rounded-sm bg-[var(--color-pending-tint)] px-0.5 font-semibold text-[var(--color-text)] underline decoration-[var(--color-status-pending)] underline-offset-2">{part.text}</mark>
                  : <span key={i}>{part.text}</span>
              ))}
            </p>
          </li>
        ))}
      </ul>
      {item.matches_truncated && (
        <p className="text-[11px] text-[var(--color-text-muted)]">This run has more matches than the ones shown.</p>
      )}
    </li>
  );
}

function PartlyIndexed({ page }: { page: ContentSearchPage }) {
  const { total, run_ids: ids } = page.partly_indexed;
  const more = total - ids.length;
  return (
    <div
      role="note"
      aria-label="Partly indexed runs"
      className="rounded border border-[color-mix(in_oklab,var(--color-status-pending)_45%,transparent)] bg-[var(--color-pending-tint)] px-3 py-2 text-xs text-[var(--color-text)]"
    >
      <p>
        {plural(total, 'run', 'runs')} within these filters {total === 1 ? 'is' : 'are'} only partly in the index, so this
        search can miss text in {total === 1 ? 'it' : 'them'}. A missing match does not mean the text is absent.
      </p>
      {ids.length > 0 && (
        <p className="mt-1 font-mono text-[11px] text-[var(--color-text-muted)] [overflow-wrap:anywhere]">
          {ids.join(', ')}{more > 0 ? `, and ${more} more` : ''}
        </p>
      )}
    </div>
  );
}

function Answer({ asked, page, onOpenRun }: { asked: SearchForm; page: ContentSearchPage; onOpenRun: (runId: string) => void }) {
  const shown = page.items.length;
  const limit = boundedLimit(asked.limit);
  return (
    <div className="space-y-3">
      {page.incomplete && <PartlyIndexed page={page} />}
      {shown === 0 ? (
        <EmptyState variant="inline" message={page.incomplete ? 'No match in the indexed text.' : 'No run matches.'} />
      ) : page.truncated ? (
        <PartNotice testId="content-search-part" shown={`More runs match than the ${limit} shown.`}>
          Raise the limit (at most {MAX_LIMIT}) or narrow the search: there is no next page.
        </PartNotice>
      ) : (
        <p className="text-xs text-[var(--color-text-muted)]">{plural(shown, 'run matches.', 'runs match.')}</p>
      )}
      {shown > 0 && (
        <ul aria-label="Runs that match" className="space-y-2">
          {page.items.map((item) => (
            <Result key={item.run_id} item={item} markers={page.snippet_markers} onOpenRun={onOpenRun} />
          ))}
        </ul>
      )}
    </div>
  );
}

export default function ContentSearchPanel({ session, onSession, onClose, onOpenRun }: ContentSearchPanelProps) {
  const [form, setForm] = useState<SearchForm>(session?.form ?? EMPTY_FORM);
  const [outcome, setOutcome] = useState<SearchOutcome | null>(session?.outcome ?? null);
  const [searching, setSearching] = useState<string | null>(null);
  // The number of the newest search: the answer of an older one is dropped.
  const newest = useRef(0);
  const request = useRef<AbortController | null>(null);
  const ids = { text: useId(), status: useId(), since: useId(), until: useId(), limit: useId(), hint: useId() };

  // The entry keeps what the panel shows, for its next opening.
  useEffect(() => { onSession({ form, outcome }); }, [form, outcome, onSession]);
  // Closing the panel ends a search that is still on its way.
  useEffect(() => () => {
    newest.current += 1;
    request.current?.abort();
  }, []);

  const ready = form.text.trim() !== '';
  const command = searchCommand(form);
  const set = (change: Partial<SearchForm>) => setForm((f) => ({ ...f, ...change }));

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!ready) return;
    const mine = (newest.current += 1);
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const asked = { ...form, text: form.text.trim(), limit: boundedLimit(form.limit) };
    setSearching(asked.text);
    api.searchRunContent(searchQuery(asked), controller.signal)
      .then((page) => {
        if (mine !== newest.current) return;
        setOutcome({ state: 'answer', asked, page });
        setSearching(null);
      })
      .catch((error: unknown) => {
        if (mine !== newest.current) return;
        setOutcome({ state: 'failure', asked, failure: failureOf(error) });
        setSearching(null);
      });
  };

  return (
    <Drawer title="Search inside runs (experimental)" onClose={onClose} widthClass="max-w-2xl">
      <div className="space-y-4 text-xs">
        <p id={ids.hint} className="text-[var(--color-text-muted)]">
          Searches the text that runs stored: model calls, tool calls, the trace and the run record. What the
          workload printed is not searched. All words must match; a word that ends in * matches the start of a
          word. Read-only.
        </p>

        <form onSubmit={submit} className="space-y-3" aria-describedby={ids.hint}>
          <div>
            <label htmlFor={ids.text} className={labelClass}>Text</label>
            <input
              id={ids.text}
              value={form.text}
              onChange={(e) => set({ text: e.target.value })}
              autoComplete="off"
              spellCheck={false}
              className={`${fieldClass} w-full font-mono`}
            />
          </div>
          <div className="flex flex-wrap items-end gap-3">
            <div>
              <label htmlFor={ids.status} className={labelClass}>Status</label>
              <select id={ids.status} value={form.status} onChange={(e) => set({ status: e.target.value })} className={fieldClass}>
                <option value="">Any</option>
                {STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
            </div>
            <div>
              <label htmlFor={ids.since} className={labelClass}>From</label>
              <input id={ids.since} type="date" value={form.since} onChange={(e) => set({ since: e.target.value })} className={`${fieldClass} font-mono`} />
            </div>
            <div>
              <label htmlFor={ids.until} className={labelClass}>To</label>
              <input id={ids.until} type="date" value={form.until} onChange={(e) => set({ until: e.target.value })} className={`${fieldClass} font-mono`} />
            </div>
            <div>
              <label htmlFor={ids.limit} className={labelClass}>Most runs</label>
              <input
                id={ids.limit}
                type="number"
                min={1}
                max={MAX_LIMIT}
                value={form.limit}
                onChange={(e) => set({ limit: e.target.value === '' ? DEFAULT_LIMIT : Number(e.target.value) })}
                className={`${fieldClass} w-20 font-mono`}
              />
            </div>
            {/* Not disabled while a search runs: a new search cancels the one on its way. */}
            <Button type="submit" variant="primary" size="sm" disabled={!ready}>Search</Button>
          </div>
        </form>

        <div className="flex flex-col sm:flex-row items-start gap-2 rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2">
          <code data-testid="content-search-command" className="sm:flex-1 min-w-0 max-w-full text-xs font-mono text-[var(--color-text)] [overflow-wrap:anywhere]">
            {command}
          </code>
          <CopyButton text={command} label="Copy command" />
        </div>
        <p className="text-2xs text-[var(--color-text-faint)]">
          The same search in a terminal, on the host that holds the capsules. Only there: one stream with --stream, and
          rebuilding the index with --reindex.
        </p>

        <p role="status" className={searching === null ? 'sr-only' : 'text-[var(--color-text-muted)]'}>
          {searching === null ? '' : `Searching for “${searching}”…`}
        </p>

        {outcome && (
          <section aria-label="Results" className="space-y-3">
            <p data-testid="content-search-for" className="text-[var(--color-text-muted)]">
              Results for <span className="font-mono text-[var(--color-text)] [overflow-wrap:anywhere]">“{outcome.asked.text}”</span>
            </p>
            {outcome.state === 'failure' ? (
              <p role="alert" className="rounded border border-[color-mix(in_oklab,var(--color-status-failure)_45%,transparent)] bg-[var(--color-danger-tint)] px-3 py-2 text-[var(--color-status-failure)] break-words">
                {outcome.failure.text}
              </p>
            ) : (
              <Answer asked={outcome.asked} page={outcome.page} onOpenRun={onOpenRun} />
            )}
          </section>
        )}
      </div>
    </Drawer>
  );
}
