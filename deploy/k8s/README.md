# NovaFabric Kubernetes Deployment Guide

This directory contains manifests for deploying the NovaFabric collector tier on Kubernetes.

## Status

**planned** — The Kubernetes collector profile is Phase 2 of the NovaFabric cluster-scale
roadmap. The `ghcr.io/mskazemi/novafabric-collector:latest` image is not yet published;
see `collector/` for the Go module build target.

These manifests do not run as written today
([collector reference](../../docs/collector-reference.md)):

- `configmap-collector.yaml` uses the `kafka` exporter, which no collector build in this
  repository includes, and the NovaSeal `keystore_endpoint`, which the processor refuses.
- The liveness and readiness probes and the `metrics` port expect internal metrics on
  `:8888`. The OCB build (`collector/ocb/builder-config.yaml`, **experimental**) serves
  them there; the `novafabric-collector` binary built from `collector/cmd/` opens no
  metrics port and rejects `service::telemetry::metrics`.

**The gateway collector has no authentication.** Its OTLP receivers on 4317 and 4318 accept
whatever any client that reaches them sends, over plain text, and what arrives goes on into
the pipeline meant to sign it. `networkpolicy-gateway-collector.yaml` admits pods of the
`novafabric` namespace only, and works only if the cluster's CNI plugin implements
NetworkPolicy. Add a peer there for a sender elsewhere, and do not expose the Service outside
the cluster.

---

## 1. Prerequisites

| Component | Minimum version | Notes |
|---|---|---|
| Kubernetes | 1.28 | Any distribution (EKS, GKE, AKS, kubeadm) |
| `kubectl` | 1.28 | Matching server version |
| Kafka | 3.6+ | External; accessible from the cluster |
| NovaSeal KMS | 0.1.0 | `src/novafabric/trust/novaseal/` |
| Fluent Bit | 3.0 | Included as DaemonSet; image pulled from `fluent/fluent-bit:3.0` |

---

## 2. Apply Order

Apply manifests in this order to satisfy dependencies:

```bash
# 1. Create namespace
kubectl apply -f namespace.yaml

# 2. Create secrets (edit the example first — never apply the .example file directly)
cp secret-novaseal-mtls.yaml.example secret-novaseal-mtls.yaml
# Edit secret-novaseal-mtls.yaml with real base64-encoded certificates
kubectl apply -f secret-novaseal-mtls.yaml

# 3. Create ConfigMap
kubectl apply -f configmap-collector.yaml

# 4. Restrict who may connect, then deploy the gateway collector
kubectl apply -f networkpolicy-gateway-collector.yaml
kubectl apply -f deployment-gateway-collector.yaml

# 5. Expose gateway collector service
kubectl apply -f service.yaml

# 6. Deploy node-side log collector
kubectl apply -f daemonset-fluent-bit.yaml
```

---

## 3. Environment Variables

These environment variables must be provided via Kubernetes Secrets or a ConfigMap.
The Deployment references `novafabric-collector-secrets` by name.

| Variable | Description | Required |
|---|---|---|
| `NOVASEAL_KMS_ENDPOINT` | NovaSeal KMS gRPC endpoint for batch signing | Yes |
| `KAFKA_BOOTSTRAP_SERVERS` | Kafka bootstrap server(s) (`host:port,host:port`) | Yes |
| `OTLP_COLLECTOR_HOST` | Host name of the gateway collector Service the Fluent Bit output sends to on port 4318 (set in the DaemonSet; a host name, not a URL) | Set |

The Kafka topic is fixed (`nova.evidence` in `configmap-collector.yaml`); no cluster
identifier is read by these manifests.

Create the required secret:

```bash
kubectl create secret generic novafabric-collector-secrets \
  --namespace=novafabric \
  --from-literal=novaseal-kms-endpoint=grpc://novaseal:50051 \
  --from-literal=kafka-bootstrap-servers=kafka:9092
```

---

## 4. Scaling Notes

The gateway collector Deployment defaults to 2 replicas. Scale horizontally for
higher throughput:

```bash
kubectl scale deployment novafabric-gateway-collector \
  --namespace=novafabric \
  --replicas=4
```

Resource limits per replica (see `deployment-gateway-collector.yaml`):
- CPU: 100m request / 500m limit
- Memory: 128Mi request / 512Mi limit

At 100K events/sec cluster-wide, 2 replicas with default batch settings (1000 events,
5s timeout) are sufficient for initial validation. See ADR-0043 for performance targets.

---

## 5. Spool Directory

The Fluent Bit DaemonSet reads from `/var/lib/novafabric/spool/**/*.jsonl` on each node.
This path must be created by the agent SDK before events are written:

```python
# In the novafabric Python SDK (local mode):
# NOVAFABRIC_SPOOL_DIR=/var/lib/novafabric/spool/<run_id>/events.jsonl
```

The spool is mounted read-only. Fluent Bit keeps its read offsets in
`/var/lib/novafabric/fluent-bit-state/tail-spool.db`, a separate hostPath
(`DirectoryOrCreate`) mounted read-write, so lines written while its pod was down are read
when it returns. A spool file it has not seen before is read from the start
(`Read_from_Head On`).

The hostPath mount assumes the agent runs as a Pod on the same node. For sidecar
injection patterns, mount the spool as an emptyDir shared between the agent
container and the Fluent Bit sidecar.

**No pre-stop drain.** Nothing here drains a spool when a pod ends, and a `preStop` hook for it is
**out of scope**. Kubernetes runs that hook only when it stops a container itself (a deletion, an
eviction, a failed liveness probe), not when the container completes or crashes, so an agent that
simply finishes would never be drained by it. The hostPath spool above does not need one: it
outlives the pod, and Fluent Bit goes on reading it. An `emptyDir` is deleted with the pod, and
what a sidecar has not sent by then is lost: use the hostPath for events you must keep.
