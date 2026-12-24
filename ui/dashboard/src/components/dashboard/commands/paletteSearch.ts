/**
 * The command palette's live search: runs, assets and incidents by id or name.
 *
 * One instance serves one opening of the palette. Runs are searched per query;
 * assets and incidents are filtered here, so they are read once and reused. A failed
 * read is not kept: the next query tries again. A search with a failed read rejects
 * with what the other reads found, so it never reads as "no matches". A source this
 * server does not serve is not a failed read: it is left out.
 */
import { api } from '../../../lib/api';
import { mayRead } from '../../../lib/featureGate';
import type { Command } from '../../ui/CommandPalette';

/** A search in which at least one read failed; `partial` holds what the rest found. */
export class PaletteSearchError extends Error {
  constructor(readonly partial: Command[]) {
    super('search failed');
    this.name = 'PaletteSearchError';
  }
}

/** `load`, remembered; a rejection is forgotten. */
function once<T>(load: () => Promise<T[]>): () => Promise<T[]> {
  let kept: Promise<T[]> | null = null;
  return () => {
    kept ??= load().catch((e: unknown) => {
      kept = null;
      throw e;
    });
    return kept;
  };
}

export function createPaletteSearch(
  openRun: (runId: string) => void,
  openEntity: (tab: 'registry' | 'incidents', id: string) => void,
): (query: string) => Promise<Command[]> {
  const listAssets = once(async () => (
    (await mayRead('registry')) ? (await api.listAssets({ limit: 100 })).assets : []));
  const listIncidents = once(async () => {
    if (!(await mayRead('incidents'))) return [];
    const r = await api.incidentList();
    // A failed store read answers 200 `{ ok: false, incidents: [] }`.
    if (r.ok === false) throw new Error(r.error || 'incidents could not be read');
    return r.incidents;
  });
  return async (q) => {
    const ql = q.toLowerCase();
    let failed = false;
    const orNone = <T,>(read: Promise<T[]>) => read.catch((): T[] => { failed = true; return []; });
    const [runs, assets, incidents] = await Promise.all([
      orNone(api.searchRuns({ q, limit: 6 }).then(r => r.items)),
      orNone(listAssets()),
      orNone(listIncidents()),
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
    if (failed) throw new PaletteSearchError(out);
    return out;
  };
}
