#!/usr/bin/env bash
# Two tenants' MCP tool calls bound to a real API server's audit log. Status: experimental.
#
# Usage:
#   scripts/k8s_binding_kind_smoke.sh
#
# What it does, in order (examples/k8s-two-tenant-binding/):
#   1. creates a kind cluster with a unique name whose API server writes an audit log, its
#      kubeconfig in a private temp dir: your ~/.kube/config is never read or written;
#   2. creates two namespaces with a read-only, namespaced role each, and checks with
#      `kubectl auth can-i` that no identity can do more;
#   3. makes the tool calls with short-lived service account tokens through `nova capture`
#      and `nova mcp-proxy`, and checks that no token is in any file they left;
#   4. without a network: signs and binds the evidence, swaps it between the tenants, checks a
#      statement with a program that does not use NovaFabric, and prints what is NOT covered;
#   5. ALWAYS deletes the cluster and the temp dir on exit.
#
# Requires: docker, kind (v0.33.0, the release helm-kind.yml pins), kubectl, unshare, and the
# repository's venv (.venv, from `uv sync --all-extras --frozen`). About 2 GB of free disk. If
# unprivileged user namespaces are blocked, step 4 needs `sudo` without a password.
#
# Environment:
#   NOVA_BINDING_OUT=<dir>      copy the evidence and report.json there (must not exist)
#   NOVA_KIND_VERSION_CHECK=0   allow a kind release other than KIND_VERSION
#   PYTHON=<path>               interpreter with NovaFabric (default .venv/bin/python)
set -euo pipefail

# Keep equal to .github/workflows/helm-kind.yml ("Create Kind cluster").
KIND_VERSION="v0.33.0"
KIND_NODE_IMAGE="kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5"

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXAMPLE="$REPO/examples/k8s-two-tenant-binding"
PYTHON="${PYTHON:-$REPO/.venv/bin/python}"
CLUSTER="nova-binding-$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/nova-binding.XXXXXX")"
chmod 0700 "$WORK"
export KUBECONFIG="$WORK/kubeconfig"
CREATED=0

log() { printf '[binding] %s\n' "$*" >&2; }
die() { printf '[binding] FAIL: %s\n' "$*" >&2; exit 1; }

diagnostics() {
  log "API server flags and the end of its log and of the audit log:"
  docker exec "$CLUSTER-control-plane" grep -n audit /etc/kubernetes/manifests/kube-apiserver.yaml >&2 || true
  docker exec "$CLUSTER-control-plane" sh -c \
    'tail -n 40 /var/log/containers/kube-apiserver-*.log; tail -n 5 /var/log/kubernetes/audit.log' >&2 || true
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
  rm -rf "$WORK"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

preflight() {
  local tool version
  for tool in docker kind kubectl unshare; do
    command -v "$tool" >/dev/null 2>&1 || die "$tool not found on PATH"
  done
  docker info >/dev/null 2>&1 || die "the Docker daemon is not reachable"
  "$PYTHON" -c 'import novafabric' 2>/dev/null \
    || die "$PYTHON cannot import novafabric; run: uv sync --all-extras --frozen"
  version="$(kind version | awk '{print $2}')"
  if [ "$version" != "$KIND_VERSION" ] && [ "${NOVA_KIND_VERSION_CHECK:-1}" != 0 ]; then
    die "kind $version found, $KIND_VERSION expected (the node image is built for it); set NOVA_KIND_VERSION_CHECK=0 to try anyway"
  fi
  [ ! -e "${NOVA_BINDING_OUT:-$WORK/none}" ] || die "$NOVA_BINDING_OUT already exists"
  # Before the cluster is created, so a machine that cannot do it fails at once.
  if unshare --user --map-root-user --net true 2>/dev/null; then
    OFFLINE=(unshare --user --map-root-user --net)
  elif sudo -n unshare --net true 2>/dev/null; then
    OFFLINE=(sudo -n unshare --net setpriv --reuid "$(id -u)" --regid "$(id -g)" --clear-groups)
  else
    die "cannot run a program without a network: neither user namespaces nor sudo work"
  fi
}

create_cluster() {
  log "creating kind cluster $CLUSTER ($KIND_NODE_IMAGE)"
  # Set before the create: a create that fails half-way can leave a node container.
  CREATED=1
  # From the example's directory: kind.yaml names the audit policy by a relative path.
  (cd "$EXAMPLE" && kind create cluster --name "$CLUSTER" --image "$KIND_NODE_IMAGE" \
    --config kind.yaml --kubeconfig "$KUBECONFIG" --wait 120s >&2)
  kubectl apply --validate=strict -f "$EXAMPLE/tenants.yaml" >&2
}

# can <yes|no> <user> <kubectl auth can-i arguments...>
can() {
  local want="$1" user="$2" got
  shift 2
  got="$(kubectl auth can-i "$@" --as "$user" 2>/dev/null || true)"
  [ "${got%% *}" = "$want" ] || die "$user, $*: '$got', expected '$want'"
}

check_rights() {
  local a="system:serviceaccount:tenant-a:reader" b="system:serviceaccount:tenant-b:reader"
  local visitor="system:serviceaccount:tenant-b:visitor" user
  can yes "$a" list configmaps -n tenant-a
  can yes "$b" list configmaps -n tenant-b
  can yes "$visitor" list configmaps -n tenant-a
  can no "$a" list configmaps -n tenant-b
  can no "$b" list configmaps -n tenant-a
  can no "$visitor" list configmaps -n tenant-b
  for user in "$a" "$b" "$visitor"; do
    can no "$user" list configmaps --all-namespaces
    can no "$user" get secrets -n tenant-a
    can no "$user" get secrets -n tenant-b
    can no "$user" create pods -n tenant-a
    can no "$user" create pods -n tenant-b
    can no "$user" impersonate serviceaccounts -n tenant-a
    can no "$user" '*' '*' --all-namespaces
  done
  log "each identity can list the ConfigMaps of one namespace and nothing else that was asked"
}

collect() {
  local server
  mkdir -m 0700 "$WORK/tokens"
  (
    umask 077
    kubectl create token reader -n tenant-a --duration=10m >"$WORK/tokens/reader-a"
    kubectl create token reader -n tenant-b --duration=10m >"$WORK/tokens/reader-b"
    kubectl create token visitor -n tenant-b --duration=10m >"$WORK/tokens/visitor"
    printf 'not-a-token-of-this-cluster' >"$WORK/tokens/invalid"
    kubectl config view --raw --minify \
      -o jsonpath='{.clusters[0].cluster.certificate-authority-data}' | base64 -d >"$WORK/ca.crt"
  )
  server="$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')"
  log "making the tool calls"
  "$PYTHON" "$EXAMPLE/run.py" collect "$WORK/out" --api-server "$server" \
    --ca-file "$WORK/ca.crt" --tokens "$WORK/tokens" --audit-node "$CLUSTER-control-plane" >&2
  rm -rf "$WORK/tokens"
  kubectl version -o json >"$WORK/out/kubernetes-version.json"
}

check_offline() {
  local status=0 key
  if "${OFFLINE[@]}" "$PYTHON" -c \
    'import socket; socket.create_connection(("1.1.1.1", 443), timeout=5)' 2>/dev/null; then
    die "the offline check can reach a network"
  fi
  log "checking the evidence without a network"
  "${OFFLINE[@]}" env NOVAFABRIC_HOME="$WORK/home" \
    "$PYTHON" "$EXAMPLE/run.py" check "$WORK/out" || status=$?
  if [ -n "${NOVA_BINDING_OUT:-}" ]; then
    # run.py removes its signing keys itself, unless it was killed.
    mkdir -p "$WORK/out/keys"
    find "$WORK/out/keys" -type f ! -name '*.pub.pem' -delete
    cp -R "$WORK/out" "$NOVA_BINDING_OUT"
    log "the evidence is in $NOVA_BINDING_OUT"
  fi
  [ "$status" = 0 ] || die "a case did not come out as expected (as_expected: false above)"
  key="$(find "$WORK/out/keys/tenant-a" -name '*.pub.pem')"
  "${OFFLINE[@]}" "$PYTHON" -I "$EXAMPLE/check_statement.py" "$WORK/out/statements/a-own.json" \
    "$key" "$WORK/out/audit.jsonl" "$WORK/out/calls/a-own/trace.json" >&2 \
    || die "the checker that does not use NovaFabric disagrees"
}

preflight
create_cluster
check_rights
collect
check_offline
log "OK"
