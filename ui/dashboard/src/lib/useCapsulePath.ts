import { useEffect, useState } from 'react';
import { api } from './api';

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
