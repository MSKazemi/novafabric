import LineageGraph from '../lineage/LineageGraph';
import { lineageEdges, registry } from '../../lib/fixtures';

/** The lineage graph over the showcase's sample edges. */
export default function ShowcaseLineage() {
  return (
    <LineageGraph
      edges={lineageEdges}
      assets={registry.assets}
      initialSelectedNodeId="asset:code-review-prompt@0.1.0"
    />
  );
}
