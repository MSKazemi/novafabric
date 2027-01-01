import { useEffect, useState } from 'react';
import { api } from './api';
import { pathWord, type CommandWord } from './shell';

/** The capsule directory of a run, or null while the server has not named it. */
export function useCapsulePath(runId: string | null): string | null {
  const [found, setFound] = useState<{ runId: string; path: string } | null>(null);
  useEffect(() => {
    if (!runId) return;
    let current = true;
    // A failed read leaves the gap in the command line; the panel's own request says why.
    Promise.resolve()
      .then(() => api.getRunManifest(runId))
      .then((run) => { if (current && run.capsule_path) setFound({ runId, path: run.capsule_path }); })
      .catch(() => { if (current) setFound(null); });
    return () => { current = false; };
  }, [runId]);
  return found && found.runId === runId ? found.path : null;
}

/**
 * The capsule directory of the run in a field, as a word of a command. A gap until the run
 * is one the server listed or answered for, so that typing does not read each prefix.
 */
export function useCapsuleWord(field: string, listed: readonly string[], answeredFor?: string): CommandWord {
  const id = field.trim();
  return pathWord(useCapsulePath(id && (id === answeredFor || listed.includes(id)) ? id : null));
}
