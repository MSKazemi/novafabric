#!/usr/bin/env bash
# Test-bed proof of the Slurm epilog's job-end spool drain (deploy/hpc/epilog.sh):
# the real prolog.sh and epilog.sh run by a real slurmd, the real forwarder, and a
# TLS NATS JetStream server as the destination. A disposable test fixture, NOT a
# production deployment. Run by `testbed.sh test`, on a cluster that is already up.
#
# Every case ends a job whose spool holds unforwarded events:
#   bare    epilog without a wrapper: it has no server address, the spool is kept
#   drain   epilog behind a wrapper that sets it: nothing is left behind
#   down    destination unreachable: the spool is kept
#   bounded pass limit reached: the rest is kept
# In every case the job leaves the queue and the node is not drained.
#
# The events are written by root: an unprivileged job cannot write the spool the
# prolog creates (asserted below), so this proves the drain, not who fills the spool.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
P=/shared/epilog-proof

compose() { docker compose -f "$HERE/docker-compose.yml" --profile epilog "$@"; }
log() { printf '[slurm-testbed epilog] %s\n' "$*" >&2; }
die() { printf '[slurm-testbed epilog] FAIL: %s\n' "$*" >&2; exit 1; }
on() { local node="$1"; shift; compose exec -T "$node" "$@"; }
ctl() { on slurmctld "$@"; }

BUILD="$(mktemp -d)"
cleanup() {
  local n
  for n in slurmctld c1 c2; do
    on "$n" sed -i '/# epilog-drain proof$/d' /etc/slurm/slurm.conf || true
  done
  ctl scontrol reconfigure || true
  compose rm -sf hub >/dev/null 2>&1 || true
  rm -rf "$BUILD"
}
trap cleanup EXIT

log "building novafabric-spool-forwarder"
docker build -q -f "$HERE/forwarder.Dockerfile" -o "$BUILD" "$REPO/collector" >/dev/null

log "installing the prolog, the epilog and its wrapper in $P"
ctl sh -c "rm -rf $P && mkdir -m 0755 $P"
ctl sh -c "cat > $P/novafabric-spool-forwarder" < "$BUILD/novafabric-spool-forwarder"
ctl sh -c "cat > $P/prolog.sh" < "$REPO/deploy/hpc/prolog.sh"
ctl sh -c "cat > $P/epilog.sh" < "$REPO/deploy/hpc/epilog.sh"
# Slurm gives the epilog no PATH and none of the forwarder's variables.
ctl sh -c "cat > $P/wrapper.sh" <<WRAPPER
#!/bin/sh
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
if [ -f $P/epilog.env ]; then
    set -a; . $P/epilog.env; set +a
fi
exec $P/epilog.sh
WRAPPER
ctl sh -c "chmod 0755 $P/*.sh $P/novafabric-spool-forwarder"
on c1 install -m 0755 "$P/novafabric-spool-forwarder" /usr/local/bin/

log "starting the destination NATS server (TLS, token, JetStream)"
ctl sh -c "umask 077 && cd $P \
  && openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 2 -subj /CN=hub \
       -addext subjectAltName=DNS:hub -addext keyUsage=critical,keyCertSign,digitalSignature \
       -keyout hub.key -out hub.crt 2>/dev/null \
  && token=nf\$(openssl rand -hex 32) \
  && printf 'listen: \"0.0.0.0:4222\"\nhttp: \"0.0.0.0:8222\"\ntls { cert_file: \"$P/hub.crt\", key_file: \"$P/hub.key\" }\nauthorization { token: \"%s\" }\njetstream { store_dir: \"/data\" }\n' \"\$token\" > nats.conf \
  && printf 'NOVA_NATS_URL=tls://%s@hub:4222\nNOVAFABRIC_SPOOL_NATS_CA=$P/hub.crt\nNOVAFABRIC_SPOOL_CREATE_STREAM=1\nNOVAFABRIC_SPOOL_FORWARDER=$P/novafabric-spool-forwarder\n' \"\$token\" > env.good"
compose up -d --wait hub

for n in slurmctld c1 c2; do
  on "$n" sh -c "printf '%s # epilog-drain proof\n' 'Prolog=$P/prolog.sh' 'Epilog=$P/wrapper.sh' >> /etc/slurm/slurm.conf"
done
ctl scontrol reconfigure

# Messages the destination's streams hold.
hub_messages() {
  ctl python3 -c 'import json,urllib.request; print(json.load(urllib.request.urlopen("http://hub:8222/jsz", timeout=5))["messages"])'
}

# wait_for <what> <command...>: retry for 120 s.
wait_for() {
  local what="$1" deadline=$((SECONDS + 120)); shift
  until "$@" >/dev/null 2>&1; do
    [ "$SECONDS" -lt "$deadline" ] || die "timed out waiting for $what"
    sleep 1
  done
}
job_gone() { [ -z "$(ctl squeue -h -j "$1" 2>/dev/null)" ]; }
node_idle() { [ "$(ctl sinfo -h -N -n c1 -o %t | head -n 1)" = idle ]; }

# run_job <events>: run a job on c1, put <events> events in its spool as two
# segments, end the job, and wait for the epilog. Sets SPOOL.
run_job() {
  local events="$1" job
  ctl sh -c 'rm -f /shared/work/release /shared/work/writable'
  job="$(compose exec -T -u nova -w /shared/work slurmctld sbatch --parsable -w c1 -o /dev/null --wrap \
    'd=/tmp/novafabric/$SLURM_JOB_ID; if [ -w "$d" ]; then echo yes; else echo no; fi > /shared/work/writable
     while [ ! -e /shared/work/release ]; do sleep 0.2; done')"
  SPOOL="/tmp/novafabric/$job"
  wait_for "job $job to run" ctl test -s /shared/work/writable
  [ "$(ctl cat /shared/work/writable)" = no ] \
    || die "the job can write its spool: update this proof and the docs that say it cannot"
  on c1 python3 - "$SPOOL" "$events" <<'PY'
import json, struct, sys

spool, events = sys.argv[1], int(sys.argv[2])
half = events // 2
for seq, ids in enumerate((range(half), range(half, events))):
    with open(f"{spool}/{seq:020d}.jsonl", "wb") as fh:
        # pid, sequence, write complete, version, reserved (collector/internal/spool)
        fh.write(struct.pack("<IQBBH", 1, seq, 1, 1, 0))
        fh.writelines(json.dumps({"event_id": f"{spool}-{i}", "run_id": "proof"}).encode() + b"\n" for i in ids)
PY
  ctl touch /shared/work/release
  wait_for "job $job to leave the queue" job_gone "$job"
  wait_for "c1 to be idle, not drained" node_idle
  on c1 cat "$SPOOL/epilog.log" >&2
}

# Segment files left in the last job's spool.
kept() { on c1 sh -c "ls $SPOOL/*.jsonl 2>/dev/null | wc -l"; }
logged() { on c1 grep -qE "$1" "$SPOOL/epilog.log" || die "epilog.log does not say: $1"; }

log "case bare: no wrapper settings"
run_job 4
[ "$(kept)" = 2 ] || die "bare: the spool was not kept"
logged 'spool( drain failed: exit [0-9]+;)? .*kept'

log "case drain: events left at job end are forwarded"
ctl cp "$P/env.good" "$P/epilog.env"
run_job 4
[ "$(kept)" = 0 ] || die "drain: events left behind"
logged "spool $SPOOL drained"
[ "$(hub_messages)" = 4 ] || die "drain: the destination does not hold the 4 events"

log "case down: destination unreachable"
compose stop hub
run_job 4
[ "$(kept)" = 2 ] || die "down: the spool was not kept"
logged 'spool drain failed: exit 1; spool .* kept'
compose up -d --wait hub

log "case bounded: one pass of at most 1000 events"
ctl sh -c "cat $P/env.good > $P/epilog.env && echo NOVAFABRIC_EPILOG_DRAIN_PASSES=1 >> $P/epilog.env"
run_job 3000
[ "$(kept)" -ge 1 ] || die "bounded: nothing was kept"
logged 'not empty after the drain limits; kept'

log "PASS: the epilog drains a job's spool, or keeps it and says so"
