import { useCallback, useEffect, useRef, useState } from 'react';
import { COPIED_MS, COPY_FAILED_MESSAGE, COPY_OK_MESSAGE } from '../components/ui/CopyButton';

export type CopyState = 'idle' | 'copied' | 'failed';

/**
 * Copying for buttons that draw their own label (elsewhere use `CopyButton`). "copied" is
 * reported only after the clipboard took the text. A refused or missing clipboard (an
 * insecure context) reads "failed", which stays until the next copy.
 */
export function useCopyText() {
  const [outcome, setOutcome] = useState<{ key: string; ok: boolean } | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = useRef(0);
  useEffect(() => () => { if (timer.current !== null) clearTimeout(timer.current); }, []);

  const copy = useCallback(async (text: string, key = '') => {
    const mine = ++latest.current;
    if (timer.current !== null) clearTimeout(timer.current);
    let ok = true;
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      ok = false;
    }
    if (mine !== latest.current) return;
    setOutcome({ key, ok });
    if (ok) timer.current = setTimeout(() => setOutcome(null), COPIED_MS);
  }, []);

  const stateOf = (key = ''): CopyState =>
    outcome === null || outcome.key !== key ? 'idle' : outcome.ok ? 'copied' : 'failed';
  const message = outcome === null ? '' : outcome.ok ? COPY_OK_MESSAGE : COPY_FAILED_MESSAGE;

  return { copy, stateOf, message };
}
