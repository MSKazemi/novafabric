#!/usr/bin/env bash
# Test-bed proof that the attempts of a requeued job can be told apart. A disposable test
# fixture, NOT a production deployment. Status: experimental. Run by `testbed.sh requeue`,
# on a cluster that is already up.
#
# One batch job is captured, then sent back to the queue with `scontrol requeue` while it is
# running, and captured again under the same job id. requeue_check.py compares the two
# capsules with what each attempt saw. Slurm holds a requeued job for about two minutes.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
P=/shared/work/requeue
FIRST_TIMEOUT_S="${FIRST_TIMEOUT_S:-180}"
SECOND_TIMEOUT_S="${SECOND_TIMEOUT_S:-480}"

compose() { docker compose -f "$HERE/docker-compose.yml" "$@"; }
log() { printf '[slurm-testbed requeue] %s\n' "$*" >&2; }
die() {
  printf '[slurm-testbed requeue] FAIL: %s\n' "$*" >&2
  as_nova sh -c "cat $P/slurm.out" >&2 || true
  [ -z "${JOB:-}" ] || as_nova scontrol show job "$JOB" >&2 || true
  exit 1
}
as_nova() { compose exec -T -u nova -w /shared/work slurmctld "$@"; }

JOB=""
cleanup() { [ -z "$JOB" ] || as_nova scancel "$JOB" >/dev/null 2>&1 || true; }
trap cleanup EXIT

as_nova sh -c "rm -rf $P && mkdir -p $P/runs $P/attempts"
as_nova sh -c "cat > $P/job.sh" <<'JOB'
#!/bin/bash
set -eu
out="$1"
# Which attempt this is comes from the files, not from the variable that is being tested.
attempt=1
if [ -e "$out/attempts/1" ]; then attempt=2; fi
NOVAFABRIC_HOME="$(mktemp -d)"
trap 'rm -rf "$NOVAFABRIC_HOME"' EXIT
export NOVAFABRIC_HOME NOVAFABRIC_SUGGEST=0
/shared/venv/bin/nova capture --output-dir "$out/runs" --environment test -- \
  /usr/bin/python3 -c "print('attempt $attempt')"
echo "$SLURM_JOB_ID ${SLURM_RESTART_COUNT-unset}" > "$out/attempts/$attempt.tmp"
mv "$out/attempts/$attempt.tmp" "$out/attempts/$attempt"
# The first attempt is still running when it is requeued.
if [ "$attempt" = 1 ]; then sleep 600; fi
JOB

JOB="$(as_nova sbatch --parsable --requeue --open-mode=append -p debug -t 15 \
  -o "$P/slurm.out" "$P/job.sh" "$P" | tr -d '\r')"
[[ "$JOB" =~ ^[0-9]+$ ]] || die "sbatch did not print a job id"
log "job $JOB: waiting for the first attempt"
as_nova timeout "$FIRST_TIMEOUT_S" sh -c "until [ -e $P/attempts/1 ]; do sleep 1; done" \
  || die "the first attempt did not finish its capture"

log "requeueing job $JOB; Slurm starts it again after about two minutes"
as_nova scontrol requeue "$JOB"
as_nova timeout "$SECOND_TIMEOUT_S" sh -c \
  "until scontrol show job $JOB | grep 'JobState=COMPLETED' >/dev/null; do sleep 2; done" \
  || die "the second attempt did not complete"
as_nova sh -c "scontrol show job $JOB | grep ' Restarts=1 ' >/dev/null" \
  || die "Slurm does not report one restart"

as_nova env NOVAFABRIC_HOME="$P/home" /shared/venv/bin/python \
  /shared/src/deploy/hpc/slurm-testbed/requeue_check.py "$P" "$JOB"
log "PASS: two attempts of job $JOB, two capsules that say which is which"
