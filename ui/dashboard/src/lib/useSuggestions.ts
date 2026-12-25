/**
 * Suggestions for a text field, read once when a view opens.
 *
 * A failed read is not an empty list: without `error` the field looked as if the
 * store held nothing to suggest. The field itself still works (the value can be
 * typed), so the failure is a notice beside it (components/ui/SuggestionsNotice.tsx),
 * never a blocked view. The error stays until a retry succeeds.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from './api';
import { isRefusal } from './freshness';

export interface Suggestions {
  values: string[];
  /** Why the read failed; null while it is unanswered or once it succeeded. */
  error: string | null;
  loading: boolean;
  retry: () => void;
}

/** `load` is read at each attempt, so an inline function is fine. `skip` holds the first read. */
export function useSuggestions(load: () => Promise<string[]>, skip = false): Suggestions {
  const [values, setValues] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const loadRef = useRef(load);
  loadRef.current = load;
  // Only the newest attempt may answer, and none after the view is gone.
  const round = useRef(0);

  const retry = useCallback(() => {
    const mine = ++round.current;
    setLoading(true);
    Promise.resolve()
      .then(() => loadRef.current())
      .then(
        (next) => {
          if (mine !== round.current) return;
          setValues(next);
          setError(null);
          setLoading(false);
        },
        (e: unknown) => {
          if (mine !== round.current) return;
          if (isRefusal(e)) setValues([]);
          setError(e instanceof Error ? e.message : String(e));
          setLoading(false);
        },
      );
  }, []);

  useEffect(() => {
    if (!skip) retry();
    return () => { round.current++; };
  }, [skip, retry]);

  return { values, error, loading, retry };
}

/** Run ids to suggest, newest page first (`limit`: the server's default page when left out). */
export function useRunIdSuggestions(limit?: number, skip = false): Suggestions {
  return useSuggestions(async () => {
    const r = await (limit === undefined ? api.listRuns() : api.listRuns({ limit }));
    return r.runs.map((run) => run.run_id);
  }, skip);
}
