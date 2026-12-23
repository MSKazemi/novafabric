/**
 * The command palette's live search: runs, assets and incidents by id or name.
 *
 * One instance serves one opening of the palette. Runs are searched per query;
 * assets and incidents are filtered here, so they are read once and reused. A failed
 * read is not kept: the next query tries again.
 */
import { api } from '../../../lib/api';
import type { Command } from '../../ui/CommandPalette';

/** `load`, remembered; a rejection answers `[]` and is forgotten. */
function once<T>(load: () => Promise<T[]>): () => Promise<T[]> {
  let kept: Promise<T[]> | null = null;
  return () => {
    kept ??= load().catch(() => {
      kept = null;
      return [];
    });
    return kept;
  };
}

export function createPaletteSearch(
  openRun: (runId: string) => void,
  openEntity: (tab: 'registry' | 'incidents', id: string) => void,
): (query: string) => Promise<Command[]> {
  const listAssets = once(() => api.listAssets({ limit: 100 }).then(r => r.assets));
  const listIncidents = once(() => api.incidentList().then(r => r.incidents));
  return async (q) => {
    const ql = q.toLowerCase();
    const [runs, assets, incidents] = await Promise.all([
      api.searchRuns({ q, limit: 6 }).then(r => r.items).catch(() => []),
      listAssets(),
      listIncidents(),
    ]);
    const out: Command[] = [];
    for (const r of runs) {
      out.push({
        id: `ent:run:${r.run_id}`,
        label: `Run ${r.run_id}`,
        group: r.status ?? 'run',
        run: () => openRun(r.run_id),
      });
    }
    for (const a of assets.filter(a => `${a.name} ${a.version}`.toLowerCase().includes(ql)).slice(0, 6)) {
      out.push({
        id: `ent:asset:${a.id}`,
        label: `${a.name} @ ${a.version}`,
        group: 'asset',
        run: () => openEntity('registry', a.id),
      });
    }
    for (const i of incidents.filter(i => i.title.toLowerCase().includes(ql)).slice(0, 6)) {
      out.push({
        id: `ent:incident:${i.id}`,
        label: `Incident: ${i.title}`,
        group: 'incident',
        run: () => openEntity('incidents', i.id),
      });
    }
    return out;
  };
}
