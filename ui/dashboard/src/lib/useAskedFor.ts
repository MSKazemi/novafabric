import { useCallback, useRef, useState } from 'react';

/**
 * Which inputs the answer on screen was asked for. Call `remember()` when asking; show the
 * answer only while `matches`, so that a verdict is never read as the verdict on what has
 * been typed since (nor a late answer as the answer to the new input).
 */
export function useAskedFor(inputs: readonly unknown[], initial?: readonly unknown[]) {
  const current = JSON.stringify(inputs);
  const latest = useRef(current);
  latest.current = current;
  const [asked, setAsked] = useState(() => (initial ? JSON.stringify(initial) : null));
  const remember = useCallback(() => setAsked(latest.current), []);
  return { matches: asked === current, remember };
}
