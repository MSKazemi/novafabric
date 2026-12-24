#!/usr/bin/env bash
# Drive the SLURM test bed (deploy/hpc/slurm-testbed): a disposable test
# fixture, NOT a production deployment. Status: experimental. See README.md.
#
# Usage (normally through the Makefile):
#   testbed.sh up      build the images, start the cluster, wait until c1 and c2
#                      are idle, then copy the checkout and create the venv
#   testbed.sh sync    copy the checkout to /shared/src and sync /shared/venv
#   testbed.sh test    sync, prove a job lands on a compute node, run the opt-in
#                      live tests and both live_slurm scripts as `nova`, then the
#                      epilog's job-end spool drain (epilog-drain.sh) and the `ranks` case
#   testbed.sh offline-mlflow
#                      sync, capture a job array on a node with no default route and
#                      publish it to MLflow afterwards (offline-mlflow.sh)
#   testbed.sh requeue sync, then capture a job, requeue it while it runs and capture it
#                      again: the capsules must tell the attempts apart (requeue.sh)
#   testbed.sh ranks   sync, then capture four ranks, requeue them, stop two captures half way,
#                      measure what capture costs, and publish to MLflow afterwards (ranks.sh)
#   testbed.sh down    remove the containers AND the volumes
#   testbed.sh logs    print every daemon's log
#   testbed.sh shell   a shell as `nova` on the submit node
#
# Requires: docker with the compose plugin, git. Nothing is published on a host
# port and nothing from the host is bind-mounted: `sync` streams the files git
# sees in this checkout (tracked + untracked, never ignored ones such as .env)
# into the shared volume. A copy rather than a read-only mount, because the test
# session writes into the tree (tests/conftest.py mints fixture keys under
# tests/fixtures/promote/keys when they are absent).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"

READY_TIMEOUT_S="${READY_TIMEOUT_S:-180}"
PARTITION=debug
SHARED_WORK=/shared/work
VENV_PYTHON=/shared/venv/bin/python

compose() { docker compose -f "$HERE/docker-compose.yml" "$@"; }
log() { printf '[slurm-testbed] %s\n' "$*" >&2; }
die() { printf '[slurm-testbed] FAIL: %s\n' "$*" >&2; exit 1; }

# Run a command on the submit node as the unprivileged user `nova`.
as_nova() { compose exec -T -u nova -w /shared/src slurmctld "$@"; }

wait_ready() {
  local deadline=$((SECONDS + READY_TIMEOUT_S)) states=""
  while [ "$SECONDS" -lt "$deadline" ]; do
    states="$(compose exec -T slurmctld sinfo -h -N -p "$PARTITION" -o '%N=%t' 2>/dev/null | sort -u | tr '\n' ' ' || true)"
    if [ "$states" = "c1=idle c2=idle " ]; then
      log "partition $PARTITION ready: $states"
      return 0
    fi
    sleep 2
  done
  compose ps >&2 || true
  compose logs --tail=50 >&2 || true
  die "c1 and c2 not idle after ${READY_TIMEOUT_S}s (last: '${states}')"
}

cmd_sync() {
  local n
  n="$(git -C "$REPO" ls-files -co --exclude-standard | wc -l)"
  log "copying $n files git sees in $REPO to /shared/src"
  # Files git still tracks but that are deleted in the working tree are skipped.
  git -C "$REPO" ls-files -z -co --exclude-standard \
    | (cd "$REPO" && while IFS= read -r -d '' f; do
         if [ -e "$f" ]; then printf '%s\0' "$f"; fi
       done) \
    | tar -C "$REPO" --null -T - -cf - \
    | compose exec -T -u nova slurmctld bash -c \
        'find /shared/src -mindepth 1 -delete && tar -C /shared/src -xf -'

  log "syncing $VENV_PYTHON (uv sync --frozen, editable /shared/src)"
  # The venv is outside the project, so compute nodes find it at the same path;
  # the cache sits on the same volume, so uv can hard-link from it.
  as_nova env \
    UV_PROJECT_ENVIRONMENT=/shared/venv \
    UV_CACHE_DIR=/shared/.uv-cache \
    UV_PYTHON=/usr/bin/python3 \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_PROGRESS=1 \
    uv sync --project /shared/src --frozen
  as_nova "$VENV_PYTHON" -c 'import sys, novafabric; print(sys.version.split()[0], novafabric.__file__)'
}

cmd_up() {
  log "building the images and starting the cluster"
  compose build
  compose up -d --wait
  wait_ready
  cmd_sync
}

cmd_test() {
  local hosts out
  cmd_sync
  log "srun -N2 hostname: a job must run on c1 and c2, not on the controller"
  hosts="$(as_nova srun -p "$PARTITION" -N2 -t 1 hostname | sort | tr '\n' ' ')"
  [ "$hosts" = "c1 c2 " ] || die "srun ran on '${hosts}', expected 'c1 c2 '"
  log "jobs ran on: $hosts"

  log "pytest tests/test_runners_slurm.py -k Live"
  # HOME and the audit log stay inside the container; nothing reaches the host's
  # NovaFabric home. No pytest cache: /shared/src is replaced on every sync.
  as_nova env \
    NOVAFABRIC_TEST_LIVE_SLURM=1 \
    NOVAFABRIC_SLURM_SHARED_DIR="$SHARED_WORK" \
    NOVAFABRIC_SLURM_VENV_PYTHON="$VENV_PYTHON" \
    NOVAFABRIC_AUDIT_LOG_PATH=/tmp/nova-testbed-audit.log \
    "$VENV_PYTHON" -m pytest tests/test_runners_slurm.py -k Live -v -rs -p no:cacheprovider \
    --junitxml=/tmp/live-slurm.xml
  # pytest exits 0 when every test skips; on the test bed a skip is a failure.
  as_nova "$VENV_PYTHON" - <<'PY'
import sys
import xml.etree.ElementTree as ET

suite = ET.parse("/tmp/live-slurm.xml").getroot()
suite = suite if suite.tag == "testsuite" else suite.find("testsuite")
tests, skipped = int(suite.get("tests", 0)), int(suite.get("skipped", 0))
print(f"live tests: {tests} collected, {skipped} skipped")
sys.exit(0 if tests >= 2 and skipped == 0 else 1)
PY

  out="$SHARED_WORK/smoke-$(date +%s)"
  log "scripts/live_slurm_smoke.py $PARTITION $out"
  as_nova env NOVAFABRIC_AUDIT_LOG_PATH=/tmp/nova-testbed-audit.log \
    "$VENV_PYTHON" scripts/live_slurm_smoke.py "$PARTITION" "$out/smoke"
  log "scripts/live_slurm_capture_e2e.py $PARTITION $out"
  as_nova env NOVAFABRIC_AUDIT_LOG_PATH=/tmp/nova-testbed-audit.log \
    "$VENV_PYTHON" scripts/live_slurm_capture_e2e.py "$PARTITION" "$out/e2e"
  log "the Slurm epilog's job-end spool drain (epilog-drain.sh)"
  bash "$HERE/epilog-drain.sh"
  log "several ranks, a requeue and stopped captures (ranks.sh)"
  bash "$HERE/ranks.sh"
  log "PASS: placement check, live tests, both live_slurm scripts, the epilog drain and the ranks"
}

cmd_down() {
  compose --profile epilog down --volumes --remove-orphans
}

case "${1:-}" in
  up) cmd_up ;;
  sync) cmd_sync ;;
  test) cmd_test ;;
  requeue)
    cmd_sync
    bash "$HERE/requeue.sh"
    ;;
  ranks)
    cmd_sync
    bash "$HERE/ranks.sh"
    ;;
  offline-mlflow)
    cmd_sync
    bash "$HERE/offline-mlflow.sh"
    ;;
  down) cmd_down ;;
  logs) compose logs --no-color ;;
  shell) compose exec -u nova -w /shared/src slurmctld bash ;;
  *) die "usage: $0 up|sync|test|offline-mlflow|requeue|ranks|down|logs|shell" ;;
esac
