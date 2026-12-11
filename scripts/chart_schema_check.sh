#!/usr/bin/env bash
# Validate the rendered Helm chart against the Kubernetes API schemas (#224).
#
# Usage: scripts/chart_schema_check.sh <out-dir>
#
# Renders deploy/helm/novafabric with seven value sets that together reach every
# template file: stock, production, every optional resource with the bundled or an
# external Postgres, the acknowledged dashboard mode, and two sets that switch on the
# remaining optional branches (pull secrets, an existing ServiceAccount, an image
# digest, the read-only root's /tmp, extra volumes, scheduling fields, an existing
# Postgres Secret, a chart-made external-database Secret). It checks that each render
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
#   KUBERNETES_VERSION     schema version (default 1.37.0, the node image helm-kind.yml
#                          pins; a test keeps the two equal)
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
  --set postgres.auth.password="$pw" "${optional[@]}" \
  --set persistence.storageClass=standard --set postgres.persistence.storageClass=standard
render optional-external-postgres "Deployment Ingress NetworkPolicy PodDisruptionBudget Route" \
  -f "$CHART/values-openshift.yaml" "${external[@]}" "${optional[@]}" \
  --set persistence.enabled=false --set route.enabled=true
render dashboard "Deployment Service" \
  --set postgres.auth.password="$pw" --set mode=dashboard --set serve.insecure=true \
  --set serve.acknowledgeInsecureExposure=i-accept-serving-evidence-over-plain-http
render branches-bundled-postgres "Deployment Service PersistentVolumeClaim Ingress" \
  --set postgres.auth.existingSecret=nova-pg --set postgres.persistence.enabled=false \
  --set 'imagePullSecrets[0].name=regcred' \
  --set serviceAccount.create=false --set serviceAccount.name=nova \
  --set image.digest="sha256:$(printf '0%.0s' $(seq 64))" \
  --set securityContext.readOnlyRootFilesystem=true \
  --set 'extraVolumes[0].name=extra' --set 'extraVolumes[0].emptyDir.medium=Memory' \
  --set 'extraVolumeMounts[0].name=extra' --set 'extraVolumeMounts[0].mountPath=/extra' \
  --set ingress.enabled=true --set ingress.className=nginx \
  --set 'ingress.annotations.nginx\.ingress\.kubernetes\.io/proxy-body-size=64m' \
  --set 'tolerations[0].key=dedicated' --set 'tolerations[0].operator=Exists' \
  --set 'tolerations[0].effect=NoSchedule' --set 'nodeSelector.kubernetes\.io/os=linux'
render branches-external-postgres "Deployment Service Secret" \
  --set postgres.enabled=false --set externalDatabase.host=pg.example.invalid \
  --set externalDatabase.password="$pw" --set mode=dashboard --set serve.insecure=true \
  --set serve.acknowledgeInsecureExposure=i-accept-serving-evidence-over-plain-http \
  --set serve.topology=false --set serve.tv5=false --set 'serve.extraArgs[0]=--no-open' \
  --set 'serviceAccount.annotations.example\.com/owner=platform'

# Route is an OpenShift CRD with no schema in the Kubernetes set: it is skipped, not
# validated.
"$KUBECONFORM" -strict -summary -skip Route -kubernetes-version "$KUBERNETES_VERSION" \
  -schema-location "$SCHEMA_LOCATION" "$OUT"/*.yaml
