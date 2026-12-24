/**
 * Unified async-mutation hook.
 *
 * Wraps any `api.*` call (or arbitrary async fn) with pending/error/result
 * state and automatic success/error toasts. This is the single pattern every
 * action button in the dashboard uses, so feedback is consistent everywhere.
 *
 * Usage:
 *   const erase = useMutation(api.piiErase, {
 *     successMessage: 'Data subject erased',
 *   });
 *   <ActionButton onClick={() => erase.run(subjectId)} pending={erase.pending}>Erase</ActionButton>
 */
import { useCallback, useRef, useState } from 'react';
import { useToast } from './ToastContext';
import { ServeApiError } from './api';

export interface UseMutationOptions<TResult> {
  /** Toast shown on success. A function receives the result for a dynamic message. */
  successMessage?: string | ((result: TResult) => string);
  /** Toast shown on error. Defaults to the thrown error's message. */
  errorMessage?: string | ((error: Error) => string);
  /**
   * The reason a body that resolved is still not a success (a refusal, or an action that
   * only partly ran), or null. Reported like `ok: false`.
   */
  failureOf?: (result: TResult) => string | null;
  /** Suppress the automatic success toast (errors still toast unless silenced). */
  silentSuccess?: boolean;
  /** Suppress the automatic error toast. */
  silentError?: boolean;
  /** Called with the result after a successful run (e.g. to refresh a list). */
  onSuccess?: (result: TResult) => void;
  /** Called after a failed run. */
  onError?: (error: Error) => void;
}

export interface MutationState<TArgs extends unknown[], TResult> {
  /**
   * Invoke the mutation. Resolves to the result, or null if it threw. A result whose
   * body is `{ ok: false, … }` is returned too, but reported as an error (error state,
   * error toast, onError) — never as a success.
   */
  run: (...args: TArgs) => Promise<TResult | null>;
  pending: boolean;
  error: string | null;
  result: TResult | null;
  /** Clear error/result back to the initial state. */
  reset: () => void;
}

/**
 * The failure message of a body that reports failure in-band (`{ ok: false, … }`), or null.
 *
 * Many routes answer HTTP 200 and signal failure in the body. Treating any resolved
 * value as success toasted "Done" / "No regression" for refusals (review
 * frontend-dashboard-04).
 */
function inBandFailure(r: unknown): string | null {
  if (r === null || typeof r !== 'object' || (r as { ok?: unknown }).ok !== false) return null;
  const body = r as { error?: unknown; detail?: unknown; summary?: unknown; message?: unknown };
  for (const v of [body.error, body.detail, body.message, body.summary]) {
    if (typeof v === 'string' && v.trim()) return v;
  }
  return 'the server reported a failure (ok: false)';
}

function resolveMessage<T>(
  m: string | ((arg: T) => string) | undefined,
  arg: T,
  fallback: string,
): string {
  if (m === undefined) return fallback;
  return typeof m === 'function' ? m(arg) : m;
}

export function useMutation<TArgs extends unknown[], TResult>(
  fn: (...args: TArgs) => Promise<TResult>,
  opts: UseMutationOptions<TResult> = {},
): MutationState<TArgs, TResult> {
  const { toast } = useToast();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<TResult | null>(null);
  // Guard against overlapping invocations clobbering state out of order.
  const inflight = useRef(0);

  const run = useCallback(
    async (...args: TArgs): Promise<TResult | null> => {
      const ticket = ++inflight.current;
      setPending(true);
      setError(null);
      // A new run starts from no result: a failed second run must not leave the first
      // run's verdict on screen next to its error (review frontend-dashboard-11).
      setResult(null);
      try {
        const r = await fn(...args);
        if (ticket !== inflight.current) return r; // superseded — drop state update
        setResult(r);
        const failure = inBandFailure(r) ?? opts.failureOf?.(r) ?? null;
        if (failure !== null) {
          // Kept as the result (the body often explains the refusal), reported as an error.
          const err = new Error(failure);
          setError(failure);
          if (!opts.silentError) {
            toast('error', resolveMessage(opts.errorMessage, err, failure));
          }
          opts.onError?.(err);
          return r;
        }
        if (!opts.silentSuccess) {
          toast('success', resolveMessage(opts.successMessage, r, 'Done'));
        }
        opts.onSuccess?.(r);
        return r;
      } catch (e) {
        const err =
          e instanceof ServeApiError || e instanceof Error
            ? e
            : new Error(String(e));
        if (ticket === inflight.current) setError(err.message);
        if (!opts.silentError) {
          toast('error', resolveMessage(opts.errorMessage, err, err.message));
        }
        opts.onError?.(err);
        return null;
      } finally {
        if (ticket === inflight.current) setPending(false);
      }
    },
    // opts is intentionally spread by value below to avoid stale closures while
    // keeping the callback stable across renders for typical usage.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [fn, toast, opts.successMessage, opts.errorMessage, opts.silentSuccess, opts.silentError, opts.failureOf, opts.onSuccess, opts.onError],
  );

  const reset = useCallback(() => {
    setError(null);
    setResult(null);
    setPending(false);
  }, []);

  return { run, pending, error, result, reset };
}
