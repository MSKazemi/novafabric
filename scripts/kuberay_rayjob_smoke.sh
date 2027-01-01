#!/usr/bin/env bash
# Run Capsules from a KubeRay RayJob on a throwaway kind cluster. Status: experimental.
#
# Usage:
#   scripts/kuberay_rayjob_smoke.sh
#
# What it does, in order:
#   1. builds the NovaFabric wheel of this tree in the builder stage of
#      deploy/docker/Dockerfile, and a Ray image with it (examples/kuberay-rayjob/);
#   2. creates a kind cluster with a unique name, its kubeconfig in a private temp dir:
#      your ~/.kube/config is never read or written;
#   3. creates a namespace that enforces the "restricted" Pod Security Standard, checks
#      that it refuses an ordinary pod, and installs the KubeRay operator into it with
#      namespaced rights only;
#   4. runs one RayJob on two worker pods and waits until it succeeded;
#   5. runs a second RayJob with three faults: a capsule store that is read-only, one that
#      is full, and a worker pod that this script deletes in the middle of a task;
#   6. with NOVA_RAYJOB_MATRIX=1, runs a third RayJob, the failure matrix: during it this
#      script deletes the pod of a streaming Ray Serve replica, evicts a worker pod and scales
#      one down (not run on a cluster yet);
#   7. waits until the Ray cluster is deleted, then copies the capsules from the volume
#      and compares each file with the SHA-256 computed in the cluster;
#   8. checks the copy with examples/kuberay-rayjob/check_export.py, check_faults.py and
#      check_matrix.py in a container without a network; the first also prints what is NOT
#      covered;
#   9. ALWAYS deletes the cluster, the two image tags and the temp dir on exit.
#
# Requires: docker, kind (v0.33.0, the release helm-kind.yml pins), kubectl, helm 3 or 4,
# curl; about 15 GB of free disk and 10 GB of free memory. The Ray base image is about
# 1 GB to download.
#
# Environment:
#   NOVA_RAYJOB_OUT=<dir>       copy the exported capsules and pip list there (must not exist)
#   NOVA_KIND_VERSION_CHECK=0   allow a kind release other than KIND_VERSION
#   NOVA_RAYJOB_MATRIX=1        also run the failure matrix and check it
set -euo pipefail

# Keep equal to .github/workflows/helm-kind.yml ("Create Kind cluster").
KIND_VERSION="v0.33.0"
KIND_NODE_IMAGE="kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5"
# The digest is the one the KubeRay Helm repository's index.yaml lists.
KUBERAY_VERSION="1.8.0"
KUBERAY_CHART_SHA256="5a52af6c4781fb2e85404cda7c88c759a7dfd3697fa1246e59a46768f17da29f"
KUBERAY_IMAGE_TAG="v1.8.0@sha256:3c3fa129852bdf8801e885189c0561d8848e73be5745f2204a49760216d42a58"

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXAMPLE="$REPO/examples/kuberay-rayjob"
NAMESPACE="nova-rayjob"               # as in the manifests
IMAGE="novafabric-rayjob:local"       # as in the manifests
RANDOM_ID="$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')"
CLUSTER="nova-rayjob-$RANDOM_ID"
WHEEL_IMAGE="novafabric-rayjob-wheel:$RANDOM_ID"
WHEEL_CONTAINER="nova-rayjob-wheel-$RANDOM_ID"
JOB_TIMEOUT_S=900
WORK="$(mktemp -d "${TMPDIR:-/tmp}/nova-rayjob.XXXXXX")"
chmod 0700 "$WORK"
export KUBECONFIG="$WORK/kubeconfig"
CREATED=0
BUILT=0

log() { printf '[rayjob] %s\n' "$*" >&2; }
die() { printf '[rayjob] FAIL: %s\n' "$*" >&2; exit 1; }
kc() { kubectl --namespace "$NAMESPACE" "$@"; }

diagnostics() {
  log "state of the namespace:"
  kc get rayjobs,rayclusters,pods,pvc -o wide >&2 || true
  kc get events --sort-by=.lastTimestamp 2>/dev/null | tail -n 30 >&2 || true
  local pod
  for pod in $(kc get pods -o name 2>/dev/null); do
    log "last lines of $pod"
    kc logs "$pod" --all-containers --tail=40 >&2 || true
  done
  kc exec "$(kc get pods -l ray.io/node-type=head -o name 2>/dev/null | head -n 1)" -- \
    sh -c 'tail -n 60 /tmp/ray/session_latest/logs/job-driver-*.log' >&2 2>/dev/null || true
}

cleanup() {
  local status=$?
  trap - EXIT INT TERM
  if [ "$CREATED" = 1 ]; then
    [ "$status" = 0 ] || diagnostics
    log "deleting kind cluster $CLUSTER"
    kind delete cluster --name "$CLUSTER" --kubeconfig "$KUBECONFIG" >&2 \
      || log "WARNING: remove it with: kind delete cluster --name $CLUSTER"
  fi
  docker rm -f "$WHEEL_CONTAINER" >/dev/null 2>&1 || true
  docker image rm "$WHEEL_IMAGE" >/dev/null 2>&1 || true
  [ "$BUILT" = 0 ] || docker image rm "$IMAGE" >/dev/null 2>&1 || true
  rm -rf "$WORK"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

preflight() {
  local tool version
  for tool in docker kind kubectl helm curl sha256sum tar; do
    command -v "$tool" >/dev/null 2>&1 || die "$tool not found on PATH"
  done
  docker info >/dev/null 2>&1 || die "the Docker daemon is not reachable"
  version="$(kind version | awk '{print $2}')"
  if [ "$version" != "$KIND_VERSION" ] && [ "${NOVA_KIND_VERSION_CHECK:-1}" != 0 ]; then
    die "kind $version found, $KIND_VERSION expected (the node image is built for it); set NOVA_KIND_VERSION_CHECK=0 to try anyway"
  fi
  if docker image inspect "$IMAGE" >/dev/null 2>&1; then
    die "an image $IMAGE already exists; remove it first: this run would replace and delete it"
  fi
  [ ! -e "${NOVA_RAYJOB_OUT:-$WORK/none}" ] || die "$NOVA_RAYJOB_OUT already exists"
}

build_image() {
  local context="$WORK/image"
  log "building the wheel of this tree"
  docker build --quiet --target builder -t "$WHEEL_IMAGE" \
    -f "$REPO/deploy/docker/Dockerfile" "$REPO" >/dev/null
  docker create --name "$WHEEL_CONTAINER" "$WHEEL_IMAGE" >/dev/null
  mkdir "$context"
  docker cp "$WHEEL_CONTAINER:/build/dist/." "$WORK/dist" >/dev/null
  cp "$WORK"/dist/novafabric-*.whl "$EXAMPLE"/{Dockerfile,job.py,check_export.py,faults.py,check_faults.py,matrix.py,check_matrix.py} "$context/"
  log "building the Ray image"
  BUILT=1
  docker build -t "$IMAGE" "$context" >&2
}

create_cluster() {
  log "creating kind cluster $CLUSTER ($KIND_NODE_IMAGE)"
  # Set before the create: a create that fails half-way can leave a node container.
  CREATED=1
  kind create cluster --name "$CLUSTER" --image "$KIND_NODE_IMAGE" \
    --kubeconfig "$KUBECONFIG" --wait 120s >&2
  kind load docker-image "$IMAGE" --name "$CLUSTER" >&2
}

install_operator() {
  local chart="$WORK/kuberay-operator.tgz" refusal
  kubectl apply -f "$EXAMPLE/namespace.yaml" >&2
  if refusal="$(kc run ordinary --image=busybox --dry-run=server \
    --overrides='{"spec":{"serviceAccountName":"rayjob-workload"}}' 2>&1)"; then
    die "the namespace accepts a pod without a restricted security context"
  fi
  grep -q 'violates PodSecurity "restricted' <<<"$refusal" || die "unexpected refusal: $refusal"
  curl -fsSL --retry 3 -o "$chart" \
    "https://github.com/ray-project/kuberay-helm/releases/download/kuberay-operator-$KUBERAY_VERSION/kuberay-operator-$KUBERAY_VERSION.tgz"
  echo "$KUBERAY_CHART_SHA256  $chart" | sha256sum -c - >&2
  log "installing the KubeRay operator $KUBERAY_VERSION with rights in $NAMESPACE only"
  helm install kuberay-operator "$chart" --namespace "$NAMESPACE" \
    --set singleNamespaceInstall=true --set-string image.tag="$KUBERAY_IMAGE_TAG" \
    --wait --timeout 5m >&2
}

job_state() {
  kc get rayjob "$1" -o jsonpath='{.status.jobDeploymentStatus}/{.status.jobStatus}'
}

wait_for_job() {
  local job="$1" deadline state=""
  log "waiting for the RayJob $job (at most ${JOB_TIMEOUT_S}s)"
  deadline=$((SECONDS + JOB_TIMEOUT_S))
  while [ "$SECONDS" -lt "$deadline" ]; do
    state="$(job_state "$job")"
    case "$state" in
      Complete/SUCCEEDED) log "the RayJob $job succeeded"; return 0 ;;
      Complete/* | Failed/*) die "the RayJob $job ended as $state: $(kc get rayjob "$job" -o jsonpath='{.status.message}')" ;;
    esac
    sleep 5
  done
  die "the RayJob $job did not finish in ${JOB_TIMEOUT_S}s; last state: $state"
}

wait_until_cluster_is_gone() {
  local deadline=$((SECONDS + 240))
  log "waiting until the Ray cluster is deleted"
  while [ -n "$(kc get rayclusters -o name)$(kc get pods -l ray.io/node-type -o name)" ]; do
    [ "$SECONDS" -lt "$deadline" ] || die "the Ray cluster is still there after 240s"
    sleep 3
  done
}

run_job() {
  kubectl apply --validate=strict -f "$EXAMPLE/rayjob.yaml" >&2
  wait_for_job nova-capture
  wait_until_cluster_is_gone
}

# Waits until a task of the RayJob $1 writes the name of its worker pod to $2, and sets POD.
wait_for_pod() {
  local job="$1" file="$2" deadline head
  POD=""
  log "waiting until $job names a pod in $file"
  deadline=$((SECONDS + JOB_TIMEOUT_S))
  while [ -z "$POD" ]; do
    [ "$SECONDS" -lt "$deadline" ] || die "no task of $job named its pod in ${JOB_TIMEOUT_S}s"
    case "$(job_state "$job")" in
      Complete/* | Failed/*) die "the RayJob $job ended before it wrote $file" ;;
    esac
    sleep 3
    head="$(kc get pods -l ray.io/node-type=head -o name | head -n 1)"
    [ -n "$head" ] || continue
    POD="$(kc exec "$head" -c ray -- cat "$file" 2>/dev/null || true)"
  done
  [[ "$POD" =~ ^${job}-[a-z0-9-]+$ ]] || die "not a pod of this job: $POD"
  [ "$(kc get pod "$POD" -o jsonpath='{.metadata.labels.ray\.io/node-type}')" = worker ] \
    || die "$POD is not a worker pod"
}

# The pod with the name $1 and the id $2 is gone: the fault really happened.
wait_until_pod_is_gone() {
  local deadline=$((SECONDS + 240))
  while [ "$(kc get pod "$1" --ignore-not-found -o jsonpath='{.metadata.uid}')" = "$2" ]; do
    [ "$SECONDS" -lt "$deadline" ] || die "the pod $1 is still there after 240s"
    sleep 3
  done
}

pod_uid() { kc get pod "$1" -o jsonpath='{.metadata.uid}'; }

run_faults() {
  local uid
  kubectl apply --validate=strict -f "$EXAMPLE/faults-rayjob.yaml" >&2
  wait_for_pod nova-faults /capsules/faults/pod-to-delete
  uid="$(pod_uid "$POD")"
  log "deleting worker pod $POD during its task"
  kc delete pod "$POD" --force --grace-period=0 >&2
  wait_for_job nova-faults
  wait_until_pod_is_gone "$POD" "$uid"
  wait_until_cluster_is_gone
}

run_matrix() {
  local uid cluster
  kubectl apply --validate=strict -f "$EXAMPLE/matrix-rayjob.yaml" >&2

  wait_for_pod nova-matrix /capsules/matrix/stream.pod
  uid="$(pod_uid "$POD")"
  log "deleting worker pod $POD while its replica streams an answer"
  kc delete pod "$POD" --force --grace-period=0 >&2
  wait_until_pod_is_gone "$POD" "$uid"

  wait_for_pod nova-matrix /capsules/matrix/evicted.pod
  uid="$(pod_uid "$POD")"
  log "evicting worker pod $POD during its task"
  printf '{"apiVersion":"policy/v1","kind":"Eviction","metadata":{"name":"%s","namespace":"%s"}}\n' \
    "$POD" "$NAMESPACE" >"$WORK/eviction.json"
  kubectl create --raw "/api/v1/namespaces/$NAMESPACE/pods/$POD/eviction" \
    -f "$WORK/eviction.json" >&2
  wait_until_pod_is_gone "$POD" "$uid"

  wait_for_pod nova-matrix /capsules/matrix/scaled-down.pod
  uid="$(pod_uid "$POD")"
  cluster="$(kc get rayclusters -o name | head -n 1)"
  log "scaling the workers down to one: KubeRay removes $POD"
  kc patch "$cluster" --type=json -p "[
    {\"op\": \"replace\", \"path\": \"/spec/workerGroupSpecs/0/replicas\", \"value\": 1},
    {\"op\": \"add\", \"path\": \"/spec/workerGroupSpecs/0/scaleStrategy\",
     \"value\": {\"workersToDelete\": [\"$POD\"]}}]" >&2
  wait_until_pod_is_gone "$POD" "$uid"

  wait_for_job nova-matrix
  wait_until_cluster_is_gone
}

export_capsules() {
  local out="$WORK/export"
  kubectl apply --validate=strict -f "$EXAMPLE/export-pod.yaml" >&2
  kc wait --for=condition=Ready pod/capsule-export --timeout=120s >&2
  kc exec capsule-export -- test ! -e /var/run/secrets/kubernetes.io \
    || die "the pod has a service account token"
  kc exec capsule-export -- sh -c \
    'cd /capsules && find . -type f -print0 | sort -z | xargs -0 sha256sum' >"$WORK/files.sha256"
  [ -s "$WORK/files.sha256" ] || die "the volume holds no file"
  mkdir "$out"
  kc exec capsule-export -- tar -C /capsules -cf - . | tar -C "$out" --no-same-owner -xf -
  (cd "$out" && sha256sum -c --strict --quiet "$WORK/files.sha256") \
    || die "the copy differs from the volume"
  log "copied $(wc -l <"$WORK/files.sha256") files; every SHA-256 matches"
  chmod -R a+rX "$out"  # the check runs as the image's user, not as yours
}

run_offline() {
  docker run --rm --network none --read-only --tmpfs /tmp -e NOVAFABRIC_HOME=/tmp/novafabric \
    -v "$WORK/export:/export:ro" "$IMAGE" python "/home/ray/nova-rayjob/$1" "$2"
}

check_offline() {
  local failed=0
  log "checking the copy without a network"
  run_offline check_export.py /export || failed=1
  run_offline check_faults.py /export/faults || failed=1
  [ "${NOVA_RAYJOB_MATRIX:-}" != 1 ] || run_offline check_matrix.py /export/matrix || failed=1
  if [ -n "${NOVA_RAYJOB_OUT:-}" ]; then
    cp -R "$WORK/export" "$NOVA_RAYJOB_OUT"
    docker run --rm --network none "$IMAGE" cat /home/ray/nova-rayjob.freeze.txt \
      >"$NOVA_RAYJOB_OUT/image-packages.txt"
    log "the export is in $NOVA_RAYJOB_OUT"
  fi
  [ "$failed" = 0 ] || die "the offline check found a problem"
}

preflight
build_image
create_cluster
install_operator
run_job
run_faults
[ "${NOVA_RAYJOB_MATRIX:-}" != 1 ] || run_matrix
export_capsules
check_offline
log "OK"
