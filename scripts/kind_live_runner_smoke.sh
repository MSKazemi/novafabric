#!/usr/bin/env bash
# Live KubernetesRunner smoke on a throwaway Kind cluster. Status: experimental.
#
# Usage:
#   scripts/kind_live_runner_smoke.sh            # or: make test-live-k8s
#   NOVA_KIND_WITH_HELM=1 scripts/kind_live_runner_smoke.sh
#                                                # also build the image from this tree and
#                                                # run scripts/helm_kind_smoke.sh run
#
# What it does, in order:
#   1. creates a Kind cluster with a unique name (nova-live-<random>), from the same
#      Kind release and digest-pinned node image as .github/workflows/helm-kind.yml,
#      with its kubeconfig in a private temp dir: your ~/.kube/config is never read
#      or written;
#   2. runs `NOVAFABRIC_TEST_LIVE_KUBERNETES=1 pytest tests/test_runners_kubernetes.py
#      -k Live -v -rs` against it, with HOME, XDG dirs and the audit log isolated in
#      the temp dir and NOVAFABRIC_CAPSULE_DIR unset, and fails if any test skipped;
#   3. with NOVA_KIND_WITH_HELM=1, builds deploy/docker/Dockerfile as
#      novafabric-ci:kind, loads it into the node and runs the Helm lifecycle;
#   4. ALWAYS deletes the cluster and the temp dir on exit, success or failure.
#
# Requires: docker, kind (v0.33.0, the release helm-kind.yml pins), kubectl, and the
# repository's venv (.venv, from `uv sync --all-extras --frozen`). With
# NOVA_KIND_WITH_HELM=1 also helm, curl and jq. The Kind node pulls alpine:3.20
# (the live test's image) from Docker Hub.
#
# Environment:
#   NOVA_KIND_WITH_HELM=1        also run the Helm lifecycle (step 3)
#   NOVA_KIND_VERSION_CHECK=0    allow a Kind release other than KIND_VERSION
#   NOVA_KIND_CLUSTER=<name>     cluster name (default nova-live-<random>); it must
#                                not exist yet, so an existing cluster is never deleted
#   PYTHON=<path>                interpreter for pytest (default .venv/bin/python)
set -euo pipefail

# Keep equal to .github/workflows/helm-kind.yml ("Create Kind cluster").
KIND_VERSION="v0.33.0"
KIND_NODE_IMAGE="kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5"

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-$REPO/.venv/bin/python}"
CLUSTER="${NOVA_KIND_CLUSTER:-nova-live-$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/nova-kind-live.XXXXXX")"
chmod 0700 "$WORK"
export KUBECONFIG="$WORK/kubeconfig"
CREATED=0

log() { printf '[kind-live] %s\n' "$*" >&2; }
die() { printf '[kind-live] FAIL: %s\n' "$*" >&2; exit 1; }

cleanup() {
  local status=$?
  trap - EXIT INT TERM
  if [ "$CREATED" = 1 ]; then
    log "deleting Kind cluster $CLUSTER"
    kind delete cluster --name "$CLUSTER" --kubeconfig "$KUBECONFIG" >&2 \
      || log "WARNING: could not delete cluster $CLUSTER; remove it with: kind delete cluster --name $CLUSTER"
  fi
  rm -rf "$WORK"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

need() { command -v "$1" >/dev/null 2>&1 || die "$1 not found on PATH"; }

preflight() {
  local tool version
  for tool in docker kind kubectl; do need "$tool"; done
  if [ "${NOVA_KIND_WITH_HELM:-0}" = 1 ]; then
    for tool in helm curl jq; do need "$tool"; done
  fi
  [ -x "$PYTHON" ] || die "no Python at $PYTHON (run: uv sync --all-extras --frozen, or set PYTHON)"
  docker info >/dev/null 2>&1 || die "the Docker daemon is not reachable"
  version="$(kind version | awk '{print $2}')"
  if [ "$version" != "$KIND_VERSION" ]; then
    if [ "${NOVA_KIND_VERSION_CHECK:-1}" = 0 ]; then
      log "WARNING: kind $version, not $KIND_VERSION; the pinned node image may not start"
    else
      die "kind $version found, $KIND_VERSION expected (the node image is built for it); set NOVA_KIND_VERSION_CHECK=0 to try anyway"
    fi
  fi
  # Fail closed: a listing that fails must not read as "the name is free".
  local clusters
  clusters="$(kind get clusters 2>/dev/null)" || die "could not list Kind clusters"
  if grep -Fx -- "$CLUSTER" >/dev/null <<<"$clusters"; then
    die "a Kind cluster named $CLUSTER already exists; pick another NOVA_KIND_CLUSTER"
  fi
}

create_cluster() {
  log "creating Kind cluster $CLUSTER ($KIND_NODE_IMAGE)"
  # Set before the create: a create that fails half-way can leave a node container.
  CREATED=1
  if ! kind create cluster --name "$CLUSTER" --image "$KIND_NODE_IMAGE" \
    --kubeconfig "$KUBECONFIG" --wait 120s 2>"$WORK/create.err"; then
    cat "$WORK/create.err" >&2
    # Someone else created this name between the check and the create: not ours to delete.
    grep -q 'already exist' "$WORK/create.err" && CREATED=0
    die "kind create cluster failed"
  fi
  cat "$WORK/create.err" >&2
  kubectl cluster-info >/dev/null
  # The live test creates its Job in `default` with the default service account,
  # which the controller manager creates shortly after the API server is up.
  local deadline=$((SECONDS + 120))
  while [ "$SECONDS" -lt "$deadline" ]; do
    kubectl -n default get serviceaccount default >/dev/null 2>&1 && return 0
    sleep 2
  done
  die "service account default/default did not appear within 120s"
}

run_live_tests() {
  local home="$WORK/home" report="$WORK/live-k8s.xml"
  mkdir -p "$home"
  log "pytest tests/test_runners_kubernetes.py -k Live"
  (
    cd "$REPO"
    # HOME, XDG and the audit log stay in the temp dir; kubectl keeps reaching the
    # cluster through KUBECONFIG, which does not depend on HOME.
    env -u NOVAFABRIC_CAPSULE_DIR \
      HOME="$home" \
      XDG_CONFIG_HOME="$home/.config" \
      XDG_DATA_HOME="$home/.local/share" \
      XDG_CACHE_HOME="$home/.cache" \
      NOVAFABRIC_AUDIT_LOG_PATH="$WORK/audit.log" \
      NOVAFABRIC_TEST_LIVE_KUBERNETES=1 \
      "$PYTHON" -m pytest tests/test_runners_kubernetes.py -k Live -v -rs \
      -p no:cacheprovider --junitxml="$report"
  )
  # pytest exits 0 when every test skips; here a skip is a failure.
  "$PYTHON" - "$report" <<'PY'
import sys
import xml.etree.ElementTree as ET

suite = ET.parse(sys.argv[1]).getroot()
suite = suite if suite.tag == "testsuite" else suite.find("testsuite")
tests, skipped = int(suite.get("tests", 0)), int(suite.get("skipped", 0))
print(f"live tests: {tests} collected, {skipped} skipped")
sys.exit(0 if tests >= 1 and skipped == 0 else 1)
PY
}

run_helm_smoke() {
  log "building deploy/docker/Dockerfile as novafabric-ci:kind"
  docker build -f "$REPO/deploy/docker/Dockerfile" -t novafabric-ci:kind "$REPO"
  kind load docker-image novafabric-ci:kind --name "$CLUSTER"
  log "scripts/helm_kind_smoke.sh run"
  (
    cd "$REPO"
    # It acts on the current kubectl context: this cluster, through KUBECONFIG.
    STATE_DIR="$WORK/helm-state" bash scripts/helm_kind_smoke.sh run
  )
}

preflight
create_cluster
run_live_tests
if [ "${NOVA_KIND_WITH_HELM:-0}" = 1 ]; then
  run_helm_smoke
  log "PASS: live KubernetesRunner tests and the Helm lifecycle"
else
  log "PASS: live KubernetesRunner tests"
fi
