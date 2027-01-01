# janusgraph Helm Chart

Minimal Helm chart for deploying JanusGraph 1.1.0 as the NovaFabric lineage
v3 tier (distributed graph DB).

## Quick start

```bash
helm install janusgraph ./deploy/helm/janusgraph \
  --namespace novafabric \
  --create-namespace
```

Connect with the JanusGraphLineageStore:

```python
from novafabric.lineage.backends.janusgraph import JanusGraphLineageStore

store = JanusGraphLineageStore(
    gremlin_endpoint="ws://janusgraph.novafabric.svc.cluster.local:8182/gremlin"
)
```

## Configuration

| Parameter | Default | Description |
|---|---|---|
| `replicaCount` | `1` | Number of JanusGraph replicas |
| `image.tag` | `1.1.0` | JanusGraph Docker image tag |
| `gremlinPort` | `8182` | Gremlin WebSocket port |
| `service.type` | `ClusterIP` | Kubernetes service type |
| `networkPolicy.enabled` | `true` | Restrict who may connect to the Gremlin port (see below) |
| `networkPolicy.ingressFrom` | `[]` | NetworkPolicy peers that may connect; empty means the release namespace |
| `persistence.size` | `10Gi` | PVC size for graph data |
| `persistence.keepOnUninstall` | `true` | `helm uninstall` leaves the PVC in place |
| `config.storageBackend` | `berkeleyje` | JanusGraph storage backend (`berkeleyje` for single-node; `cassandra` or `hbase` for cluster) |
| `config.indexSearchBackend` | `lucene` | Index backend (`lucene` for single-node; `elasticsearch` for cluster) |
| `resources.requests.memory` | `1Gi` | JVM heap request |
| `resources.limits.memory` | `4Gi` | JVM heap limit |

## Who can connect

Gremlin Server, as the image ships it, **asks for no password**. A client that reaches port
8182 can read and change the whole graph and have the server run Groovy scripts. The chart
therefore installs a NetworkPolicy that admits pods of the release namespace only.

- A client in another namespace needs an entry in `networkPolicy.ingressFrom`. The list
  replaces the default, so name the release namespace too if its pods must keep access:

  ```yaml
  networkPolicy:
    ingressFrom:
      - podSelector: {}
      - namespaceSelector:
          matchLabels:
            kubernetes.io/metadata.name: analytics
  ```

- The policy has effect only if the cluster's CNI plugin implements NetworkPolicy. Without
  that, every pod in the cluster can connect.
- Every pod the policy admits has full access. Do not expose the Service outside the cluster.

## Upgrade and uninstall (works today)

- An upgrade stops the old pod before it starts the new one (`Recreate`), because both
  cannot hold the volume, so JanusGraph is unavailable for that time.
- `helm uninstall` keeps the PVC `janusgraph-data`. Reinstall under the same release name
  and namespace to use it again; a different release name is refused by Helm until you
  delete the PVC or re-annotate it. To delete the graph, after a backup:
  `kubectl delete pvc janusgraph-data -n <namespace>`.

## Cluster-scale deployment

For production multi-node deployments, override the storage and index backends:

```yaml
config:
  storageBackend: cassandra
  indexSearchBackend: elasticsearch
```

This chart deploys single-node (berkeleyje + lucene) by default, which is
suitable for development and integration testing only.

## Notes

- This chart is tagged as **v3 tier** in the lineage backend tiering (ADR-0053).
- The embedded berkeleyje backend does not support horizontal scaling.
- JanusGraph image: `janusgraph/janusgraph:1.1.0` (Apache-2.0).
- gremlinpython extra: `uv add 'novafabric[janusgraph]'`
