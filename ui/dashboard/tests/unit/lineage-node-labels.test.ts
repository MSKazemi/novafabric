/**
 * Node names from the refs the lineage store writes: `asset:local:<name>@<version>` and
 * `artifact:artifact:<run id>:<path>`. The registry prefix hid an asset's status, and every
 * artifact of a run was labelled with the run id.
 */
import { describe, expect, it } from 'vitest';
import type { AssetRecord, LineageEdgeRecord } from '../../src/lib/fixtures';
import { buildGraph } from '../../src/lib/lineage';

const edge = (target: string): LineageEdgeRecord => ({
  edge_id: target, edge_type: 'consumed', source: 'run:01RUN', target,
  capsule_run_id: '01RUN', confidence: 'observed', created_at: '2026-01-01T00:00:00Z',
  direction: 'source_to_target',
});
const ASSET = { name: 'm', version: '1.0.0', status: 'promoted', asset_type: 'model' } as AssetRecord;
const node = (target: string) => buildGraph([edge(target)], [ASSET]).nodes.find((n) => n.id === target)!.data;

describe('lineage node names', () => {
  it('finds a local asset by its name', () => {
    expect(node('asset:local:m@1.0.0')).toMatchObject({ label: 'm', subLabel: '1.0.0', status: 'promoted' });
  });

  it('keeps the status the registry recorded', () => {
    const archived = { ...ASSET, status: 'development', recorded_status: 'archived' } as AssetRecord;
    const [, asset] = buildGraph([edge('asset:local:m@1.0.0')], [archived]).nodes;
    expect(asset.data.recorded_status).toBe('archived');
  });

  it('keeps the registry of an asset from elsewhere', () => {
    const data = node('asset:hub:m@1.0.0');
    expect(data.label).toBe('hub:m');
    expect(data.status).toBeUndefined();
  });

  it.each([
    ['artifact:artifact:01RUN:out/report.txt', 'out/report.txt'],
    ['artifact:01RUN:a:b.txt', 'a:b.txt'],
  ])('labels %s with its path', (ref, path) => {
    expect(node(ref).label).toBe(path);
  });
});
