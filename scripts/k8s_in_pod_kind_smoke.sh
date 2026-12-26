#!/usr/bin/env bash
# `nova capture` inside an unprivileged pod, on a throwaway kind cluster. Status: experimental.
#
# Usage:
#   scripts/k8s_in_pod_kind_smoke.sh
#
# What it does, in order (examples/k8s-in-pod-capture/):
#   1. builds the NovaFabric wheel of this tree and an image with it and an example agent;
#   2. creates a kind cluster with a unique name, its kubeconfig in a private temp dir:
#      your ~/.kube/config is never read or written;
#   3. creates a namespace that enforces the "restricted" Pod Security Standard, checks that
#      it refuses an ordinary pod and that the pods' service account has no rights;
#   4. starts a stand-in model and a stand-in MCP server, and runs two Jobs whose pods run
#      `nova capture` themselves: an agent, and a program that is not Python. They run as a
#      user that is not root, without a service account token, on a read-only root file
#      system with one writable volume;
#   5. copies the volume, compares each file with the SHA-256 computed in the cluster, and
#      keeps the pod logs and the Job and Pod objects;
#   6. checks the copy with check_export.py in a container without a network: both calls
#      recorded, the hooks named, both capsules valid and verified, no prompt or key in a
#      log. It also prints what is NOT covered;
#   7. ALWAYS deletes the cluster, the two image tags and the temp dir on exit.
#
# Requires: docker, kind (v0.33.0, the release helm-kind.yml pins), kubectl; about 5 GB of
# free disk.
#
# Environment:
#   NOVA_IN_POD_OUT=<dir>       copy the exported files there (must not exist)
#   NOVA_KIND_VERSION_CHECK=0   allow a kind release other than KIND_VERSION
set -euo pipefail

# Keep equal to .github/workflows/helm-kind.yml ("Create Kind cluster").
KIND_VERSION="v0.33.0"
KIND_NODE_IMAGE="kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5"

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXAMPLE="$REPO/examples/k8s-in-pod-capture"
NAMESPACE="nova-in-pod"               # as in the manifests
IMAGE="novafabric-in-pod:local"       # as in the manifests
RANDOM_ID="$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')"
CLUSTER="nova-in-pod-$RANDOM_ID"
WHEEL_IMAGE="novafabric-in-pod-wheel:$RANDOM_ID"
WHEEL_CONTAINER="nova-in-pod-wheel-$RANDOM_ID"
JOB_TIMEOUT_S=360                     # a little more than the Jobs' own deadline
WORK="$(mktemp -d "${TMPDIR:-/tmp}/nova-in-pod.XXXXXX")"
chmod 0700 "$WORK"
export KUBECONFIG="$WORK/kubeconfig"
CREATED=0
BUILT=0

log() { printf '[in-pod] %s\n' "$*" >&2; }
die() { printf '[in-pod] FAIL: %s\n' "$*" >&2; exit 1; }
kc() { kubectl --namespace "$NAMESPACE" "$@"; }

diagnostics() {
  log "state of the namespace:"
  kc get jobs,pods,pvc -o wide >&2 || true
  kc get events --sort-by=.lastTimestamp 2>/dev/null | tail -n 30 >&2 || true
  local pod
  for pod in $(kc get pods -o name 2>/dev/null); do
    log "last lines of $pod"
    kc logs "$pod" --all-containers --tail=40 >&2 || true
  done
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
  for tool in docker kind kubectl sha256sum tar; do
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
  [ ! -e "${NOVA_IN_POD_OUT:-$WORK/none}" ] || die "$NOVA_IN_POD_OUT already exists"
}

build_image() {
  local context="$WORK/image"
  log "building the wheel of this tree"
  # The openai-agents extra brings openai and mcp, which the example agent imports.
  docker build --quiet --target builder --build-arg NOVA_IMAGE_EXTRAS=openai-agents \
    -t "$WHEEL_IMAGE" -f "$REPO/deploy/docker/Dockerfile" "$REPO" >/dev/null
  docker create --name "$WHEEL_CONTAINER" "$WHEEL_IMAGE" >/dev/null
  mkdir "$context"
  docker cp "$WHEEL_CONTAINER:/build/dist/." "$WORK/dist" >/dev/null
  docker run --rm "$WHEEL_IMAGE" uv export --locked --no-emit-project --no-dev \
    --extra openai-agents >"$WORK/dist/requirements.txt"
  cp "$WORK"/dist/novafabric-*.whl "$WORK/dist/requirements.txt" \
    "$EXAMPLE"/{Dockerfile,agent.py,call_model.sh,stand_ins.py,check_export.py,novaseal.yaml} "$context/"
  chmod -R a+rX "$context"  # the image's user is not you
  log "building the image"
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

check_rights() {
  local user="system:serviceaccount:$NAMESPACE:workload" refusal got what
  kubectl apply --validate=strict -f "$EXAMPLE/namespace.yaml" >&2
  if refusal="$(kc run ordinary --image=busybox --dry-run=server \
    --overrides='{"spec":{"serviceAccountName":"workload"}}' 2>&1)"; then
    die "the namespace accepts a pod without a restricted security context"
  fi
  grep -q 'violates PodSecurity "restricted' <<<"$refusal" || die "unexpected refusal: $refusal"
  for what in "get secrets" "list pods" "create pods" "get pods/log" "create pods/exec" "* *"; do
    # shellcheck disable=SC2086  # a verb and a resource
    set -f; got="$(kc auth can-i $what --as "$user" 2>/dev/null || true)"; set +f
    [ "${got%% *}" = no ] || die "the service account can: $what ('$got')"
  done
  log "the namespace refuses an ordinary pod, and the service account has none of the rights asked"
}

create_secrets() {
  mkdir -m 0700 "$WORK/secrets" "$WORK/seal"
  # Made up for this run, and in two pieces so that no secret scanner reports this file.
  printf '%s%s' "sk-" "$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')" >"$WORK/secrets/key"
  # As you, so that the private key it writes (mode 600) can be read here.
  docker run --rm --network none --read-only --tmpfs /tmp --user "$(id -u):$(id -g)" \
    -e HOME=/tmp -e NOVAFABRIC_HOME=/seal -v "$WORK/seal:/seal" "$IMAGE" nova seal init >&2
  kc create secret generic model-key --from-file=key="$WORK/secrets/key" >&2
  kc create secret generic nova-seal \
    --from-file="$WORK/seal/keys/novaseal/signing.key.pem" \
    --from-file="$WORK/seal/keys/novaseal/signing.crt.pem" >&2
}

run_job() {
  local job="$1" deadline state=""
  kubectl apply --validate=strict -f "$EXAMPLE/$job-job.yaml" >&2
  log "waiting for the Job $job (at most ${JOB_TIMEOUT_S}s)"
  deadline=$((SECONDS + JOB_TIMEOUT_S))
  while [ "$SECONDS" -lt "$deadline" ]; do
    state="$(kc get job "$job" -o jsonpath='{range .status.conditions[?(@.status=="True")]}{.type} {end}')"
    case " $state" in
      *" Complete "*) log "the Job $job completed"; return 0 ;;
      *" Failed "*) die "the Job $job failed" ;;
    esac
    sleep 3
  done
  die "the Job $job did not finish in ${JOB_TIMEOUT_S}s; last state: $state"
}

export_files() {
  local out="$WORK/export"
  mkdir -p "$out/work" "$out/logs"
  kc logs job/agent >"$out/logs/agent.log"
  kc logs job/not-python >"$out/logs/not-python.log"
  kc logs stand-ins -c model >"$out/logs/stand-ins-model.log"
  kc logs stand-ins -c tools >"$out/logs/stand-ins-tools.log"
  kc get jobs,pods -o json >"$out/objects.json"
  cp "$WORK/seal/keys/novaseal/ca.crt.pem" "$out/ca.crt.pem"
  kubectl apply --validate=strict -f "$EXAMPLE/export-pod.yaml" >&2
  kc wait --for=condition=Ready pod/export --timeout=120s >&2
  kc exec export -- bash -o pipefail -c \
    'cd /work && find . -type f -print0 | sort -z | xargs -0 sha256sum' >"$WORK/files.sha256"
  [ -s "$WORK/files.sha256" ] || die "the volume holds no file"
  kc exec export -- tar -C /work -cf - . | tar -C "$out/work" --no-same-owner -xf -
  (cd "$out/work" && sha256sum -c --strict --quiet "$WORK/files.sha256") \
    || die "the copy differs from the volume"
  log "copied $(wc -l <"$WORK/files.sha256") files; every SHA-256 matches"
  chmod -R a+rX "$out" "$WORK/secrets"  # the check runs as the image's user, not as yours
}

check_offline() {
  local failed=0
  log "checking the copy without a network"
  docker run --rm --network none --read-only --tmpfs /tmp \
    -e HOME=/tmp -e NOVAFABRIC_HOME=/tmp/novafabric \
    -v "$WORK/export:/export:ro" -v "$WORK/secrets:/secrets:ro" "$IMAGE" \
    python /opt/example/check_export.py /export --key-file /secrets/key || failed=1
  if [ -n "${NOVA_IN_POD_OUT:-}" ]; then
    cp -R "$WORK/export" "$NOVA_IN_POD_OUT"
    log "the export is in $NOVA_IN_POD_OUT"
  fi
  [ "$failed" = 0 ] || die "the offline check found a problem"
}

preflight
build_image
create_cluster
check_rights
create_secrets
kubectl apply --validate=strict -f "$EXAMPLE/stand-ins.yaml" >&2
kc wait --for=condition=Ready pod/stand-ins --timeout=120s >&2
run_job agent
run_job not-python
export_files
check_offline
log "OK"
