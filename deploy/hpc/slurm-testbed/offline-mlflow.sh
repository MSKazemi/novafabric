#!/usr/bin/env bash
# Test-bed proof of an offline job whose runs are published to MLflow afterwards. A
# disposable test fixture, NOT a production deployment. Status: experimental. Run by
# `testbed.sh offline-mlflow`, on a cluster that is already up.
#
#   1. the compute node loses its default route, so nothing outside the test bed is reachable
#   2. a job array of two tasks is captured and sealed there; the second task fails
#      on purpose. The job is given the address of a tracking server, where a listener
#      counts connections: there must be none
#   3. on the submit node, offline_mlflow_check.py verifies the capsules, meets a tracking
#      server that is down, then starts a real one, publishes twice and reads the result back
#
# MLflow is installed from PyPI into a virtual environment of its own on the shared volume.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MLFLOW_VERSION=3.19.0
NODE=c1
P=/shared/work/offline-mlflow
VENV=/shared/work/mlflow-venv
CHECK=/shared/src/deploy/hpc/slurm-testbed/offline_mlflow_check.py
JOB_TIMEOUT_S="${JOB_TIMEOUT_S:-300}"

compose() { docker compose -f "$HERE/docker-compose.yml" --profile epilog "$@"; }
log() { printf '[slurm-testbed offline-mlflow] %s\n' "$*" >&2; }
die() { printf '[slurm-testbed offline-mlflow] FAIL: %s\n' "$*" >&2; exit 1; }
as_nova() { compose exec -T -u nova -w /shared/work slurmctld "$@"; }

# The containers have no `ip` command and no right to change routes. This runs the one in
# the image that the epilog proof uses, inside the node's network, with that right.
IP_IMAGE="$(sed -n 's/^ *image: \(nats:[^ ]*\)$/\1/p' "$HERE/docker-compose.yml")"
[ -n "$IP_IMAGE" ] || die "no nats image in docker-compose.yml"
NODE_ID="$(compose ps -q "$NODE")"
[ -n "$NODE_ID" ] || die "$NODE is not running; start the test bed first (testbed.sh up)"
node_ip() {
  docker run --rm --network "container:$NODE_ID" --cap-add NET_ADMIN --entrypoint ip "$IP_IMAGE" "$@"
}

GATEWAY=""
cleanup() {
  as_nova sh -c "touch $P/stop" >/dev/null 2>&1 || true
  if [ -n "$GATEWAY" ]; then
    node_ip route add default via "$GATEWAY" || log "could not restore the default route of $NODE"
  fi
}
trap cleanup EXIT

log "installing MLflow $MLFLOW_VERSION in $VENV"
as_nova env UV_CACHE_DIR=/shared/.uv-cache UV_NO_PROGRESS=1 UV_PYTHON_DOWNLOADS=never \
  uv venv --quiet --allow-existing --python /usr/bin/python3 "$VENV"
as_nova env UV_CACHE_DIR=/shared/.uv-cache UV_NO_PROGRESS=1 UV_PYTHON_DOWNLOADS=never \
  uv pip install --quiet --python "$VENV/bin/python" "mlflow==$MLFLOW_VERSION" -e /shared/src

as_nova sh -c "rm -rf $P && mkdir -p $P/runs $P/tasks"
as_nova env HOME="$P" NOVAFABRIC_HOME="$P/seal" /shared/venv/bin/nova seal init >/dev/null
as_nova sh -c "cat > $P/payload.py" <<'PY'
import os
import sys

print("OUTPUT-MUST-STAY-LOCAL", os.environ["SLURM_ARRAY_TASK_ID"])
sys.exit(3 if os.environ["SLURM_ARRAY_TASK_ID"] == "1" else 0)
PY
as_nova sh -c "cat > $P/job.sh" <<'JOB'
#!/bin/bash
set -eu
out="$1"
# Field 2 of /proc/net/route is the destination; all zeros is the default route.
if awk 'NR > 1 && $2 == "00000000" { found = 1 } END { exit !found }' /proc/net/route; then
  echo "this node has a default route: the job is not offline" >&2
  exit 97
fi
# The databases capture keeps for itself stay on this node; only the key is shared.
NOVAFABRIC_HOME="$(mktemp -d)"
trap 'rm -rf "$NOVAFABRIC_HOME"' EXIT
cp "$out/seal/novaseal.yaml" "$NOVAFABRIC_HOME/"
# novaseal.yaml names the seal log by its absolute path, on the shared volume.
export NOVAFABRIC_SEAL_DB_PATH="$NOVAFABRIC_HOME/novaseal-merkle.db"
export NOVAFABRIC_HOME NOVAFABRIC_SUGGEST=0 MLFLOW_TRACKING_URI=http://slurmctld:5000
code=0
/shared/venv/bin/nova capture --output-dir "$out/runs" --environment test -- \
  /usr/bin/python3 "$out/payload.py" || code=$?
echo "$(hostname) $SLURM_JOB_ID $SLURM_ARRAY_JOB_ID $SLURM_ARRAY_TASK_ID $code" \
  > "$out/tasks/$SLURM_ARRAY_TASK_ID"
JOB

log "listening on slurmctld:5000, where the job is told the tracking server is"
compose exec -d -u nova slurmctld "$VENV/bin/python" "$CHECK" listen "$P"
as_nova timeout 30 sh -c "until [ -e $P/connections ]; do sleep 0.2; done" \
  || die "the listener did not start"

GATEWAY="$(node_ip route | awk '$1 == "default" && !found { print $3; found = 1 }')"
[ -n "$GATEWAY" ] || die "$NODE has no default route to remove"
log "removing the default route of $NODE"
node_ip route del default

log "running a job array of two tasks on $NODE"
as_nova timeout "$JOB_TIMEOUT_S" sbatch --wait --array=0-1 -p debug -w "$NODE" -t 5 \
  -o "$P/slurm-%a.out" "$P/job.sh" "$P" || {
  as_nova sh -c "cat $P/slurm-*.out" >&2 || true
  die "the job array did not end well"
}

log "verifying, publishing and reading back on the submit node"
as_nova env HOME=/home/nova "$VENV/bin/python" "$CHECK" publish "$P"
log "PASS: two offline runs captured with no default route and published afterwards"
