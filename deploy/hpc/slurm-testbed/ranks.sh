#!/usr/bin/env bash
# Test-bed proof of what capture leaves behind for several ranks, a requeue and a capture that
# is stopped half way, and what capture costs. A disposable test fixture, NOT a production
# deployment. Status: experimental. Run by `testbed.sh test` and `testbed.sh ranks`, on a
# cluster that is already up.
#
#   1. a job captures four ranks under `srun` on c1 and c2, is requeued, and captures them again
#   2. while Slurm holds that job, two captures are stopped half way: one gets SIGTERM, one SIGKILL
#   3. `ranks_check.py measure` times a command that does nothing, plain and captured, with one
#      rank and with four at once
#   4. ranks_check.py checks the capsules with no server running, then starts MLflow and publishes
#
# MLflow is installed from PyPI into a virtual environment of its own on the shared volume.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MLFLOW_VERSION="$(sed -n 's/^MLFLOW_VERSION=//p' "$HERE/offline-mlflow.sh")"
P=/shared/work/ranks
VENV=/shared/work/mlflow-venv
CHECK=/shared/src/deploy/hpc/slurm-testbed/ranks_check.py
FIRST_TIMEOUT_S="${FIRST_TIMEOUT_S:-240}"
SECOND_TIMEOUT_S="${SECOND_TIMEOUT_S:-540}"
STOP_TIMEOUT_S="${STOP_TIMEOUT_S:-120}"

compose() { docker compose -f "$HERE/docker-compose.yml" "$@"; }
log() { printf '[slurm-testbed ranks] %s\n' "$*" >&2; }
die() {
  printf '[slurm-testbed ranks] FAIL: %s\n' "$*" >&2
  as_nova sh -c "tail -n 40 $P/*.out" >&2 || true
  [ -z "$JOBS" ] || as_nova squeue -l >&2 || true
  exit 1
}
as_nova() { compose exec -T -u nova -w /shared/work slurmctld "$@"; }

JOBS=""
# shellcheck disable=SC2086 # one word for each job id
cleanup() { [ -z "$JOBS" ] || as_nova scancel $JOBS >/dev/null 2>&1 || true; }
trap cleanup EXIT

# submit NAME SBATCH-OPTION...: sets JOB, and writes the id where ranks_check.py reads it
submit() {
  local name="$1"
  shift
  JOB="$(as_nova sbatch --parsable -p debug -t 15 "$@" | tr -d '\r')"
  [[ "$JOB" =~ ^[0-9]+$ ]] || die "sbatch did not print a job id for $name"
  JOBS="$JOBS $JOB"
  as_nova sh -c "echo $JOB > $P/jobs/$name"
}
wait_for() { # wait_for SECONDS SHELL-CONDITION
  as_nova timeout "$1" sh -c "until $2; do sleep 1; done"
}

[ -n "$MLFLOW_VERSION" ] || die "no MLflow version in offline-mlflow.sh"
log "installing MLflow $MLFLOW_VERSION in $VENV"
as_nova env UV_CACHE_DIR=/shared/.uv-cache UV_NO_PROGRESS=1 UV_PYTHON_DOWNLOADS=never \
  uv venv --quiet --allow-existing --python /usr/bin/python3 "$VENV"
as_nova env UV_CACHE_DIR=/shared/.uv-cache UV_NO_PROGRESS=1 UV_PYTHON_DOWNLOADS=never \
  uv pip install --quiet --python "$VENV/bin/python" "mlflow==$MLFLOW_VERSION" -e /shared/src

as_nova sh -c "rm -rf $P && mkdir -p $P/runs $P/jobs $P/attempts $P/started $P/measured"
as_nova env HOME="$P" NOVAFABRIC_HOME="$P/seal" /shared/venv/bin/nova seal init >/dev/null

as_nova sh -c "cat > $P/payload.py" <<'PY'
import os
import sys
import time
from pathlib import Path

base, kind, attempt = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
if kind == "ranks":
    print("rank", os.environ["SLURM_PROCID"], "attempt", attempt, "on", os.environ["SLURMD_NODENAME"])
    sys.exit(0)
print("HALF", flush=True)
(base / "started" / kind).touch()
deadline = time.monotonic() + 60
while time.monotonic() < deadline and not (base / "started" / f"{kind}-killed").exists():
    time.sleep(0.2)
print("REACHED-THE-END", flush=True)
PY

# One capture. `exec`: Slurm's signals reach nova itself, not a shell that would end before it.
as_nova sh -c "cat > $P/capture.sh" <<'TASK'
#!/bin/bash
set -eu
out="$1" kind="$2" attempt="$3"
# The databases capture keeps for itself stay on this node; only the key is shared.
NOVAFABRIC_HOME="$(mktemp -d)"
cp "$out/seal/novaseal.yaml" "$NOVAFABRIC_HOME/"
export NOVAFABRIC_SEAL_DB_PATH="$NOVAFABRIC_HOME/novaseal-merkle.db"
export NOVAFABRIC_HOME NOVAFABRIC_SUGGEST=0
# The distributed-run variables, as a job script may set them. The capsules must not claim them.
export NOVAFABRIC_RANK="${SLURM_PROCID:-0}" NOVAFABRIC_WORLD_SIZE="${SLURM_NTASKS:-1}"
export NOVAFABRIC_GLOBAL_RUN_ID=01HZY0000000000000000000GG
export NOVAFABRIC_PARENT_RUN_ID=01HZY0000000000000000000PP
exec /shared/venv/bin/nova capture --output-dir "$out/runs/$kind" --environment test -- \
  /usr/bin/python3 "$out/payload.py" "$out" "$kind" "$attempt"
TASK

as_nova sh -c "cat > $P/ranks.job" <<'JOB'
#!/bin/bash
set -eu
out="$1"
# Which attempt this is comes from the files, not from the variable that is being tested.
attempt=1
if [ -e "$out/attempts/1" ]; then attempt=2; fi
srun -n 4 --ntasks-per-node=2 bash "$out/capture.sh" "$out" ranks "$attempt"
touch "$out/attempts/$attempt"
# The first attempt is still running when it is requeued.
if [ "$attempt" = 1 ]; then sleep 600; fi
JOB

as_nova sh -c "cat > $P/killed.job" <<'JOB'
#!/bin/bash
# SIGKILL to nova alone, as the kernel does when memory runs out.
set -eu
out="$1"
bash "$out/capture.sh" "$out" killed 1 &
nova=$!
until [ -e "$out/started/killed" ]; do sleep 0.2; done
kill -KILL "$nova"
code=0
wait "$nova" || code=$?
echo "$code" > "$out/killed.code"
touch "$out/started/killed-killed"
JOB

submit ranks --requeue --open-mode=append -N 2 -n 4 --ntasks-per-node=2 \
  -o "$P/ranks.out" "$P/ranks.job" "$P"
RANKS="$JOB"
log "job $RANKS: waiting for the captures of four ranks"
wait_for "$FIRST_TIMEOUT_S" "[ -e $P/attempts/1 ]" || die "the four ranks were not captured"
log "requeueing job $RANKS; Slurm starts it again after about two minutes"
as_nova scontrol requeue "$RANKS"

log "meanwhile: stopping one capture with SIGTERM and one with SIGKILL"
submit stopped -n 1 -o "$P/stopped.out" "$P/capture.sh" "$P" stopped 1
STOPPED="$JOB"
submit killed -n 1 -o "$P/killed.out" "$P/killed.job" "$P"
KILLED="$JOB"
wait_for "$STOP_TIMEOUT_S" "[ -e $P/started/stopped ]" || die "the capture to stop did not start"
as_nova scancel --signal=TERM --full "$STOPPED"
wait_for "$STOP_TIMEOUT_S" "[ -z \"\$(squeue -h -j $STOPPED,$KILLED 2>/dev/null)\" ]" \
  || die "the stopped jobs did not end"

wait_for "$SECOND_TIMEOUT_S" "scontrol show job $RANKS | grep 'JobState=COMPLETED' >/dev/null" \
  || die "the second attempt did not complete"
as_nova sh -c "scontrol show job $RANKS | grep ' Restarts=1 ' >/dev/null" \
  || die "Slurm does not report one restart"

log "measuring the cost of capture: one rank, then four at once"
as_nova srun -p debug -t 15 -N 1 -n 1 /shared/venv/bin/python "$CHECK" measure "$P" \
  || die "the measurement with one rank failed"
as_nova srun -p debug -t 15 -N 2 -n 4 --ntasks-per-node=2 \
  /shared/venv/bin/python "$CHECK" measure "$P" || die "the measurement with four ranks failed"

log "checking the capsules, then publishing them, on the submit node"
as_nova env HOME=/home/nova "$VENV/bin/python" "$CHECK" publish "$P" || die "ranks_check.py"
log "PASS: four ranks, a requeue and two stopped captures, checked offline and published later"
