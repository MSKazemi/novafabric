import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { useFocusTrap } from './primitives/Modal';
import { QUIET_TEXT_ON_TINT } from '../../lib/quietText';

export interface Command {
  id: string;
  label: string;
  /** Optional group/section shown as a dim suffix. */
  group?: string;
  /** Optional keyword string to widen fuzzy matching. */
  keywords?: string;
  /** The exact `nova` command that does the same in a terminal, shown beside the entry. */
  cli?: string;
  /**
   * Set for an entry that is itself a `nova` command: where it lives in the dashboard, in
   * words. The entry then shows its description and, for a CLI-only command, the reason.
   */
  place?: string;
  description?: string;
  reason?: string;
  run: () => void;
}

/** The commands that fit a query, best first; `total` also counts those left out. */
export interface CommandHits {
  items: Command[];
  total: number;
}

interface Props {
  commands: Command[];
  onClose: () => void;
  /**
   * Optional async provider for live entity results (runs, assets, incidents…).
   * Called debounced as the user types; results are appended below static matches.
   */
  search?: (query: string) => Promise<Command[]>;
  /** Loads the index of `nova` commands, once per opening. */
  index?: () => Promise<(query: string) => CommandHits>;
}

const NO_HITS: CommandHits = { items: [], total: 0 };

/** Subsequence fuzzy match: returns a score (lower = better) or null if no match. */
function fuzzyScore(query: string, text: string): number | null {
  if (!query) return 0;
  const q = query.toLowerCase();
  const t = text.toLowerCase();
  let ti = 0;
  let score = 0;
  let lastHit = -1;
  for (let qi = 0; qi < q.length; qi++) {
    const c = q[qi];
    const found = t.indexOf(c, ti);
    if (found === -1) return null;
    if (lastHit !== -1) score += found - lastHit; // reward adjacency
    lastHit = found;
    ti = found + 1;
  }
  return score + found_offset(t, q);
}

function found_offset(t: string, q: string): number {
  // Prefer earlier first-match and exact substring hits.
  const idx = t.indexOf(q);
  return idx === 0 ? -5 : idx > 0 ? -2 : 0;
}

/** A `nova` command: its name, where it lives, what it does and why it is CLI only. */
function CommandEntry({ command: { label, place, description, reason } }: { command: Command }) {
  // The spaces separate the parts in the accessible name; the layout drops them.
  return (
    <span className="min-w-0 flex-1">
      <span className="flex flex-wrap items-baseline justify-between gap-x-3">
        <code className="font-mono break-words min-w-0">{label}</code>{' '}
        <span className="text-xs">{place}</span>
      </span>{' '}
      <span className="text-xs text-[var(--color-text-faint)] line-clamp-2">{description}</span>{' '}
      {reason && <span className="block text-xs">Why: {reason}</span>}
    </span>
  );
}

/**
 * Global command palette (Cmd/Ctrl+K). Fuzzy-search across navigation targets
 * and actions, arrow keys to move, Enter to run, Esc to close.
 *
 * Accessibility: the input is an ARIA combobox that owns a listbox; the
 * highlighted row is exposed through aria-activedescendant so a screen reader
 * announces it while focus stays in the input. Focus is trapped in the dialog
 * and returns to the element that opened it on close; the result count is
 * announced through a polite live region.
 */
export default function CommandPalette({ commands, onClose, search, index }: Props) {
  const [query, setQuery] = useState('');
  // By id, not by place: results arrive late and must not move the highlight to another entry.
  const [chosen, setChosen] = useState<string | null>(null);
  const [dynamic, setDynamic] = useState<Command[]>([]);
  const [searching, setSearching] = useState(false);
  const [searchFailed, setSearchFailed] = useState(false);
  const [findCommands, setFindCommands] = useState<((query: string) => CommandHits) | null>(null);
  const [indexFailed, setIndexFailed] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  // Traps Tab inside the panel, closes on Escape, restores focus on unmount.
  const panelRef = useFocusTrap(true, onClose);
  const listboxId = useId();
  const optionId = (i: number) => `${listboxId}-opt-${i}`;

  // Live entity search: debounced, min 2 chars. Stale responses are dropped.
  useEffect(() => {
    if (!search || query.trim().length < 2) { setDynamic([]); setSearching(false); setSearchFailed(false); return; }
    let cancelled = false;
    setSearching(true);
    setSearchFailed(false);
    const handle = setTimeout(() => {
      search(query.trim())
        .then((cmds) => { if (!cancelled) setDynamic(cmds); })
        .catch((e: unknown) => {
          if (cancelled) return;
          setDynamic((e as { partial?: Command[] }).partial ?? []);
          setSearchFailed(true);
        })
        .finally(() => { if (!cancelled) setSearching(false); });
    }, 220);
    return () => { cancelled = true; clearTimeout(handle); };
  }, [query, search]);

  useEffect(() => {
    if (!index) return;
    let cancelled = false;
    index().then(
      (find) => { if (!cancelled) setFindCommands(() => find); },
      () => { if (!cancelled) setIndexFailed(true); },
    );
    return () => { cancelled = true; };
  }, [index]);

  const hits = useMemo(() => findCommands?.(query) ?? NO_HITS, [findCommands, query]);

  const results = useMemo(() => {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    const scored = commands
      .map(c => {
        const text = `${c.label} ${c.keywords ?? ''} ${c.group ?? ''} ${c.cli ?? ''}`;
        return { c, s: fuzzyScore(query, text), hasWords: words.every(w => text.toLowerCase().includes(w)) };
      })
      .filter((r): r is typeof r & { s: number } => r.s !== null)
      .sort((a, b) => a.s - b.s);
    // An entry that only shares letters with the query stands below the commands.
    const close = scored.filter(r => r.hasWords).map(r => r.c);
    const loose = scored.filter(r => !r.hasWords).map(r => r.c);
    // Someone who types `nova …` means the command, not a view that mentions it.
    const typedCommand = /^\s*nova\s+\S/i.test(query);
    return [...(typedCommand ? [...hits.items, ...close] : [...close, ...hits.items]), ...loose, ...dynamic];
  }, [commands, query, dynamic, hits]);

  const active = Math.max(0, results.findIndex(c => c.id === chosen));

  useEffect(() => { setChosen(null); }, [query]);
  useEffect(() => { inputRef.current?.focus(); }, []);

  const activeId = results.length > 0 && active < results.length ? optionId(active) : undefined;
  const typing = query.trim().length >= 2;
  const pending = searching || (typing && index !== undefined && findCommands === null && !indexFailed);
  const failureText = [
    searchFailed && 'Search failed: some results may be missing.',
    typing && indexFailed && 'The list of nova commands could not be loaded. Reload the page to try again.',
  ].filter(Boolean).join(' ');
  const leftOutText = hits.total > hits.items.length
    ? `${hits.items.length} of ${hits.total} commands shown. Add a word to narrow the list.`
    : '';
  const count = `${results.length} result${results.length === 1 ? '' : 's'}`;
  const statusText = pending && results.length === 0
    ? 'Searching…'
    : failureText
      ? (results.length === 0 ? failureText : `${count}. ${failureText}`)
      : results.length === 0
        ? 'No matches.'
        : `${count}${pending ? ', searching for more…' : ''}${leftOutText && `. ${leftOutText}`}`;

  // Keep the active row in view.
  useEffect(() => {
    const el = listRef.current?.querySelector<HTMLElement>(`[data-idx="${active}"]`);
    el?.scrollIntoView({ block: 'nearest' });
  }, [active]);

  function onKeyDown(e: React.KeyboardEvent) {
    if (e.key === 'ArrowDown') { e.preventDefault(); setChosen(results[Math.min(active + 1, results.length - 1)]?.id ?? null); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setChosen(results[Math.max(active - 1, 0)]?.id ?? null); }
    else if (e.key === 'Enter') { e.preventDefault(); const c = results[active]; if (c) { c.run(); onClose(); } }
    else if (e.key === 'Escape') { e.preventDefault(); onClose(); }
  }

  return (
    <div
      className="fixed inset-0 z-[100] flex items-start justify-center pt-[12vh] bg-black/40"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label="Command palette"
    >
      <div
        ref={panelRef}
        tabIndex={-1}
        className="w-full max-w-xl mx-4 rounded-xl border border-[var(--color-border-strong)] bg-[var(--color-bg-raised)] shadow-2xl overflow-hidden"
        onClick={e => e.stopPropagation()}
      >
        {/* Deliberately not FIELD_EDGE: the box fills the top of the modal palette, which
            identifies it; the rule under it is a divider (see docs/dashboard.md). */}
        <input
          ref={inputRef}
          value={query}
          onChange={e => setQuery(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder="Find a view, a run or a nova command…"
          aria-label="Search commands"
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={results.length > 0}
          aria-controls={listboxId}
          aria-activedescendant={activeId}
          className="w-full px-4 py-3 bg-transparent text-sm text-[var(--color-text)] outline-none border-b border-[var(--color-border)] placeholder:text-[var(--color-text-faint)]"
        />
        <p className="sr-only" role="status" aria-live="polite" aria-atomic="true">{statusText}</p>
        <div ref={listRef} id={listboxId} role="listbox" aria-label="Commands" className="max-h-[min(20rem,60vh)] overflow-y-auto py-1">
          {failureText && (
            <p aria-hidden="true" className="px-4 py-2 text-center text-xs text-[var(--color-status-failure)]">{failureText}</p>
          )}
          {results.length === 0 ? (
            !failureText && <p aria-hidden="true" className="px-4 py-6 text-center text-xs text-[var(--color-text-faint)]">{pending ? 'Searching…' : 'No matches.'}</p>
          ) : (
            results.map((c, i) => (
              <button
                key={c.id}
                id={optionId(i)}
                type="button"
                role="option"
                aria-selected={i === active}
                tabIndex={-1}
                data-idx={i}
                onMouseEnter={() => setChosen(c.id)}
                onClick={() => { c.run(); onClose(); }}
                className={[
                  'w-full flex items-center justify-between gap-3 px-4 py-2 text-left text-sm transition-colors',
                  i === active
                    ? `${QUIET_TEXT_ON_TINT} bg-[color-mix(in_oklab,var(--color-accent)_14%,transparent)] text-[var(--color-text)]`
                    : 'text-[var(--color-text-muted)] hover:text-[var(--color-text)]',
                ].join(' ')}
              >
                {c.place ? <CommandEntry command={c} /> : <span className="truncate">{c.label}</span>}
                {/* The spaces keep the accessible name readable ("Registry CLI: nova list Govern"); flex layout drops them. */}
                {c.cli && ' '}
                {c.cli && (
                  <span className="ml-auto min-w-0 truncate text-[10px] text-[var(--color-text-faint)]" title={`CLI equivalent: ${c.cli}`}>
                    <span className="sr-only">CLI:</span>{' '}
                    <code className="font-mono">{c.cli}</code>
                  </span>
                )}
                {c.cli && ' '}
                {c.group && <span className="shrink-0 text-[10px] font-mono text-[var(--color-text-faint)]">{c.group}</span>}
              </button>
            ))
          )}
        </div>
        {leftOutText && (
          <p aria-hidden="true" className="px-4 py-2 border-t border-[var(--color-border)] text-xs text-[var(--color-text-muted)]">{leftOutText}</p>
        )}
        <div aria-hidden="true" className="px-4 py-2 border-t border-[var(--color-border)] text-[10px] font-mono text-[var(--color-text-faint)] flex gap-3">
          <span>↑↓ navigate</span><span>↵ select</span><span>esc close</span>
        </div>
      </div>
    </div>
  );
}
