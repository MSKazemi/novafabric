#!/usr/bin/env bash
# Validate the rendered Helm chart against the Kubernetes API schemas (#224).
#
# Usage: scripts/chart_schema_check.sh <out-dir>
#
# Renders deploy/helm/novafabric with five value sets that together reach every
# template (stock, production, every optional resource with the bundled or an
# external Postgres, and the acknowledged dashboard mode), checks that each render
# produced the resource kinds it must, and validates every document with
# kubeconform in strict mode: an unknown field, a wrong type or a missing required
# field fails, as it would at `kubectl apply` time.
#
# Each render is written to <out-dir> first. Piping `helm template` straight into
# kubeconform would let a refused render through: kubeconform reads an empty stdin
# as "0 resources, 0 invalid" and exits 0.
#
# Environment:
#   HELM, KUBECONFORM      binaries (default: helm, kubeconform on PATH)
#   KUBERNETES_VERSION     schema version (default 1.37.0, what the Kind job runs)
#   SCHEMA_COMMIT          commit of github.com/yannh/kubernetes-json-schema the
#                          schemas are read from, so a schema update never changes
#                          a result without a reviewed change here
set -euo pipefail

OUT="${1:?usage: $0 <out-dir>}"
HELM="${HELM:-helm}"
KUBECONFORM="${KUBECONFORM:-kubeconform}"
KUBERNETES_VERSION="${KUBERNETES_VERSION:-1.37.0}"
SCHEMA_COMMIT="${SCHEMA_COMMIT:-e62c03bd5a52fd34ff6ac28d083e2a300e0ae7c1}"
CHART="${CHART:-deploy/helm/novafabric}"

[[ "$SCHEMA_COMMIT" =~ ^[0-9a-f]{40}$ ]] || { echo "SCHEMA_COMMIT must be a full commit SHA" >&2; exit 2; }
SCHEMA_LOCATION="https://raw.githubusercontent.com/yannh/kubernetes-json-schema/${SCHEMA_COMMIT}/{{.NormalizedKubernetesVersion}}-standalone{{.StrictSuffix}}/{{.ResourceKind}}{{.KindSuffix}}.json"

mkdir -p "$OUT"
# A throwaway value for the bundled Postgres' required password: a render only.
pw="render-only-$(head -c 8 /dev/urandom | od -An -tx1 | tr -d ' \n')"
external=(--set postgres.enabled=false --set externalDatabase.host=pg.example.invalid
          --set externalDatabase.existingSecret=nova-db)
optional=(--set ingress.enabled=true
          --set 'ingress.tls[0].secretName=nova-tls' --set 'ingress.tls[0].hosts[0]=novafabric.local'
          --set networkPolicy.enabled=true
          --set 'networkPolicy.ingressFrom[0].namespaceSelector.matchLabels.kubernetes\.io/metadata\.name=ingress-nginx'
          --set podDisruptionBudget.enabled=true)

# render <name> "<kinds it must contain>" [helm template args...]
render() {
  local name="$1" kinds="$2" file="$OUT/$1.yaml" kind
  shift 2
  if ! "$HELM" template nova "$CHART" "$@" >"$file"; then
    echo "::error::helm template failed for the '$name' values" >&2
    exit 1
  fi
  for kind in $kinds; do
    grep -qx "kind: $kind" "$file" || {
      echo "::error::the '$name' render has no $kind" >&2
      exit 1
    }
  done
  echo "rendered $name: $(grep -c '^kind: ' "$file") resources"
}

render stock "Deployment Service ServiceAccount PersistentVolumeClaim Secret" \
  --set postgres.auth.password="$pw"
render production "Deployment Service ServiceAccount PersistentVolumeClaim NetworkPolicy" \
  -f "$CHART/values-production.yaml" --set externalDatabase.host=pg.example.invalid \
  --set externalDatabase.existingSecret=nova-db
render optional-bundled-postgres "Deployment Ingress NetworkPolicy PodDisruptionBudget Secret" \
  --set postgres.auth.password="$pw" "${optional[@]}"
render optional-external-postgres "Deployment Ingress NetworkPolicy PodDisruptionBudget" \
  "${external[@]}" "${optional[@]}" --set persistence.enabled=false
render dashboard "Deployment Service" \
  --set postgres.auth.password="$pw" --set mode=dashboard --set serve.insecure=true \
  --set serve.acknowledgeInsecureExposure=i-accept-serving-evidence-over-plain-http

"$KUBECONFORM" -strict -summary -kubernetes-version "$KUBERNETES_VERSION" \
  -schema-location "$SCHEMA_LOCATION" "$OUT"/*.yaml
