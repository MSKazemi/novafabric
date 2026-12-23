# NovaFabric chart on OpenShift

**Status: experimental, NOT VALIDATED.** The chart has never been installed on a real
OpenShift cluster. What exists is static: an overlay, an optional Route, and tests that
check the rendered pods against a hand-written model of the `restricted-v2` SCC. The
model is not the cluster's admission plugin.

## Stock values are refused

`restricted-v2` assigns each namespace its own UID and group range. The stock chart pins
uid, gid and fsGroup 1000 (and 70 for the bundled Postgres), so admission is expected to
reject those pods. Do not work around that with `anyuid`, `privileged` or `cluster-admin`.
Use [`values-openshift.yaml`](values-openshift.yaml).

## Install

```bash
kubectl create secret generic nova-db --from-literal=password='<db password>'
helm install nova deploy/helm/novafabric \
  -f deploy/helm/novafabric/values-production.yaml \
  -f deploy/helm/novafabric/values-openshift.yaml \
  --set externalDatabase.host=my-pg.example.com \
  --set externalDatabase.existingSecret=nova-db \
  --set route.enabled=true
```

Give `values-openshift.yaml` last. Its `extraEnv` list replaces the list of earlier files.

## What the overlay does

| Area | Behaviour |
|---|---|
| UID, GID, fsGroup | Not set; the SCC assigns them |
| Root filesystem | Read-only, with an `emptyDir` at `/tmp` |
| `HOME` | `/home/nova`, so a mounted `server.yaml` is found at the same path as elsewhere |
| `LOGNAME` | `nova`, so a UID with no passwd entry still has a user name |
| State | Audit log, keyring, saved views, capsules and registry under `/data` (PVC) |
| RBAC | The chart creates no Role, ClusterRole, binding or SCC; no API token is mounted |
| Route | Off unless `route.enabled=true`; edge TLS, HTTP redirected |

With `networkPolicy.enabled=true`, allow the router, for example:

```yaml
networkPolicy:
  ingressFrom:
    - namespaceSelector:
        matchLabels:
          policy-group.network.openshift.io/ingress: ""
```

Check that label against your cluster's router namespace before relying on it.

## Limits

- Files the server writes with owner-only permissions (signing keys, the token file) are
  readable only by the UID that wrote them. The UID is fixed per namespace, so restoring
  the volume into another namespace, or moving an existing uid-1000 volume to OpenShift,
  needs the ownership changed by a storage administrator. Keep a verified backup.
- The bundled Postgres under an assigned UID is untested.
- Mirrored or disconnected registries: set `image.repository`, `image.digest` and
  `imagePullSecrets`; not tested.

## Not yet done (needs a real, approved non-production cluster)

Cold install, readiness and migration, secret injection, PVC read and write, Route and
TLS, OIDC and role checks including negative cases, network egress, rolling update and
rollback, with the OpenShift version and image digest recorded.
