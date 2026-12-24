import { useState, useCallback } from 'react';
import { currentSignIn, recallInputs, rememberInput } from '../../../../lib/signOutMemory';

/** The last values entered in `field`, newest first: for this page only, never stored. */
export function useLocalMru(field: string, max = 12): [string[], (v: string) => void] {
  const [mru, setMru] = useState<string[]>(() => recallInputs(field));
  const [mountedIn] = useState(currentSignIn);
  const push = useCallback((v: string) => {
    if (mountedIn === currentSignIn()) setMru(rememberInput(field, v, max));
  }, [field, max, mountedIn]);
  return [mru, push];
}
