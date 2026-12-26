/**
 * Runs filter bar — ADR-0232 D1 (grammar), D3 (observed-value suggestions),
 * ADR-0233 (scope), ADR-0234 D2 (honest degradation).
 *
 * The bar is a typing convenience over `nova query --where`, never a second
 * query language: the server parses with the DSL's own parser and every result
 * shows the equivalent CLI. Draft text is transient (ADR-0232 D2 carve-out) —
 * only the *applied* filter and scope reach the URL.
 */
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { api, FILTER_DIMENSIONS, type FilterRunsResult, type FilterSuggestResult } from '../../../../lib/api';
import { FIELD_BORDER_COLOR } from '../../../../lib/fieldClass';
import CopyButton from '../../../ui/CopyButton';
import Combobox from '../../../ui/Combobox';
import SegmentedControl from '../../../ui/primitives/SegmentedControl';
import UnusableCapsulesNotice from '../../../ui/UnusableCapsulesNotice';
import { activeTerm, completeTerm, FILTER_SCOPES, SCOPE_LABEL, type FilterScope } from './viewState';

export interface FilterBarProps {
  /** The applied filter (from the URL). */
  value: string;
  onApply: (text: string) => void;
  scope: FilterScope;
  onScopeChange: (scope: FilterScope) => void;
  result: FilterRunsResult | null;
  loading: boolean;
  /** Said instead of "filtering…" while the server is not ready to answer. */
  waiting?: string | null;
  error: string | null;
  /** Injectable for tests; defaults to the live endpoint. */
  suggest?: (dimension: string) => Promise<FilterSuggestResult>;
}

const MAX_VISIBLE_SUGGESTIONS = 8;
const SCOPE_SEGMENTS = FILTER_SCOPES.map(s => ({ value: s, label: s, title: SCOPE_LABEL[s] }));

export default function FilterBar({
  value,
  onApply,
  scope,
  onScopeChange,
  result,
  loading,
  waiting = null,
  error,
  suggest = api.suggestFilterValues,
}: FilterBarProps) {
  const [draft, setDraft] = useState(value);
  const [suggestions, setSuggestions] = useState<FilterSuggestResult | null>(null);
  const cache = useRef(new Map<string, FilterSuggestResult>());
  const inputId = useId();
  const errorId = useId();
  const hintId = useId();

  // Back/forward or a pasted link changes the applied filter: follow it.
  useEffect(() => { setDraft(value); }, [value]);

  const term = activeTerm(draft);
  const dimension = term && (FILTER_DIMENSIONS as readonly string[]).includes(term.dimension)
    ? term.dimension
    : null;

  useEffect(() => {
    if (!dimension) { setSuggestions(null); return; }
    const hit = cache.current.get(dimension);
    if (hit) { setSuggestions(hit); return; }
    let cancelled = false;
    suggest(dimension)
      .then(r => { if (!r.incomplete_reasons?.length) cache.current.set(dimension, r); if (!cancelled) setSuggestions(r); })
      .catch(() => { if (!cancelled) setSuggestions(null); });
    return () => { cancelled = true; };
  }, [dimension, suggest]);

  const matching = useMemo(() => {
    if (!suggestions || !term || suggestions.dimension !== term.dimension) return [];
    const p = term.partial.toLowerCase();
    return suggestions.values.filter(v => v.toLowerCase().startsWith(p));
  }, [suggestions, term]);
  const options = matching.slice(0, MAX_VISIBLE_SUGGESTIONS);

  const partialNote = !suggestions?.truncated
    ? null
    : suggestions.incomplete_reasons?.length
      ? `Partial list: ${suggestions.incomplete_reasons.join('; ')}.`
      : `Partial list — more ${dimension} values exist; type to narrow.`;

  // Nothing is said for a dimension whose values have not been read.
  let announcement = '';
  if (options.length > 0) {
    announcement = `${options.length} ${options.length === 1 ? 'suggestion' : 'suggestions'}`;
    if (suggestions?.truncated || matching.length > options.length) announcement += '. The list is partial.';
  } else if (dimension && suggestions?.dimension === dimension && suggestions.values.length > 0 && term?.partial) {
    announcement = 'No suggestions match.';
  }

  const apply = (text: string) => onApply(text.trim());

  return (
    <div className="space-y-1.5" data-testid="filter-bar">
      <div className="relative">
        <label htmlFor={inputId} className="sr-only">Filter runs</label>
        <Combobox
          id={inputId}
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? `${errorId} ${hintId}` : hintId}
          value={draft}
          onValueChange={setDraft}
          options={options}
          onPick={v => setDraft(completeTerm(draft, v))}
          onEnter={() => apply(draft)}
          // The bar is no form: Enter is only "apply".
          onKeyDown={e => { if (e.key === 'Enter') e.preventDefault(); }}
          listLabel={`Observed ${dimension} values`}
          listNote={partialNote}
          announcement={announcement}
          spellCheck={false}
          placeholder="Filter, e.g. status:error"
          className={clsx(
            'w-full text-xs rounded border bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none',
            error
              ? 'border-[var(--color-status-failure)]'
              : `${FIELD_BORDER_COLOR} focus:border-[var(--color-accent)]`,
          )}
        />
        <p id={hintId} className="mt-0.5 text-2xs text-[var(--color-text-muted)]">
          Enter applies it. Example: <code className="font-mono whitespace-nowrap">status:error -model:gpt-4o</code>
        </p>
      </div>

      <div className="flex items-center gap-1.5 flex-wrap text-[10px]">
        <span className="text-[var(--color-text-faint)]" aria-hidden="true">Scope</span>
        <SegmentedControl<FilterScope>
          radio
          aria-label="Scope"
          segments={SCOPE_SEGMENTS}
          value={scope}
          onChange={onScopeChange}
          className="font-mono"
        />
        {value && (
          <button
            type="button"
            onClick={() => { setDraft(''); apply(''); }}
            className="px-1.5 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)]"
          >
            Clear filter
          </button>
        )}
        {loading && <span role="status" className="text-[var(--color-text-faint)]">{waiting ?? 'filtering…'}</span>}
      </div>

      {error && (
        <p id={errorId} role="alert" className="text-[10px] text-[var(--color-status-failure)] break-words">
          {error}
        </p>
      )}

      {value && result && !error && (
        <div className="space-y-1">
          <p className="text-[10px] text-[var(--color-text-muted)]" data-testid="filter-summary">
            {result.items.length} of {result.matched} {SCOPE_LABEL[result.scope]}
            {result.truncated && ' — partial list, narrow the filter to see the rest'}
          </p>
          {!result.complete && result.incomplete_reasons.length > 0 && (
            <div role="note" className="rounded border border-[color-mix(in_oklab,var(--color-status-pending)_40%,transparent)] bg-[var(--color-pending-tint)] px-2 py-1 text-[10px] text-[var(--color-text-muted)]">
              <p className="font-medium">This result may be partial:</p>
              <ul className="list-disc pl-4">
                {result.incomplete_reasons.slice(0, 5).map(r => <li key={r}>{r}</li>)}
                {result.incomplete_reasons.length > 5 && (
                  <li>…and {result.incomplete_reasons.length - 5} more</li>
                )}
              </ul>
            </div>
          )}
          <UnusableCapsulesNotice block={result.unusable_capsules} />
          <div className="flex items-center gap-1.5 min-w-0">
            <code className="flex-1 truncate text-[10px] font-mono text-[var(--color-text-faint)]" title={result.cli_equivalent}>
              {result.cli_equivalent}
            </code>
            <CopyButton text={result.cli_equivalent} label="Copy CLI" className="shrink-0" />
          </div>
        </div>
      )}
    </div>
  );
}
