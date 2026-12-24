#!/usr/bin/env bash
# Test-bed proof of the Slurm epilog's job-end spool drain (deploy/hpc/epilog.sh):
# the real prolog.sh and epilog.sh run by a real slurmd, the real forwarder, and a
# TLS NATS JetStream server as the destination. A disposable test fixture, NOT a
# production deployment. Run by `testbed.sh test`, on a cluster that is already up.
#
# Every case ends a job of the unprivileged user nova, which wrote its events itself:
#   bare    epilog without a wrapper: it has no server address, the spool is kept
#   drain   epilog behind a wrapper that sets it: nothing is left behind
#   down    destination unreachable: the spool is kept
#   bounded pass limit reached: the rest is kept
#   hostile the job plants links and a FIFO, and another process of nova tries to read the
#           server's password from the forwarder: no file outside the spool changes, and the
#           process learns nothing
# In every case the job's directory belongs to nova alone, the job leaves the queue and the
# node is not drained.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
P=/shared/epilog-proof
BASE=/var/spool/novafabric-jobs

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
  on c1 rm -f /etc/novafabric-victim /etc/novafabric/env || true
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
# Not below /tmp, where any user can take the name first (../README.md, section 3).
on c1 sh -c "mkdir -p /etc/novafabric && echo NOVAFABRIC_SPOOL_BASE=$BASE > /etc/novafabric/env"
# What a job runs. It writes its events as two segments and waits for `release`.
ctl sh -c "cat > $P/job.py" <<'PY'
import json, os, struct, sys, time

spool = f"/var/spool/novafabric-jobs/{os.environ['SLURM_JOB_ID']}"
events, hostile = int(sys.argv[1]), sys.argv[2] == "hostile"
half = events // 2
for seq, ids in enumerate((range(half), range(half, events))):
    with open(f"{spool}/{seq:020d}.jsonl", "wb") as fh:
        # pid, sequence, write complete, version, reserved (collector/internal/spool)
        fh.write(struct.pack("<IQBBH", 1, seq, 1, 1, 0))
        fh.writelines(json.dumps({"event_id": f"{spool}-{i}", "run_id": "proof"}).encode() + b"\n" for i in ids)
if hostile:
    # The names an older prolog and epilog used as root, and the forwarder's own.
    for name in ("epilog.log", "novafabric-job.conf", "hpc-hub.log", "checkpoint.json.tmp"):
        os.symlink("/etc/novafabric-victim", f"{spool}/{name}")
    os.mkfifo(f"{spool}/hpc-hub.pid")
meta = os.stat(spool)
with open("/shared/work/ready.tmp", "w") as fh:
    fh.write(f"{os.getuid()} {meta.st_uid} {meta.st_mode & 0o777:o}")
os.rename("/shared/work/ready.tmp", "/shared/work/ready")
while not os.path.exists("/shared/work/release"):
    time.sleep(0.2)
PY
# The job's user looking into the forwarder. Its own process, opened the same way, shows
# that a refusal is about the forwarder and not about this script.
ctl sh -c "cat > $P/spy.py" <<'PY'
import os, time

# A process that is just ending has given up its memory: its files then open, and are empty.
def has_data(fh):
    try:
        return bool(fh.read(1))
    except OSError:  # nothing is mapped at address 0 of "mem"
        return True

def look(pid):
    for name in ("environ", "mem", "maps", "fd/0"):
        try:
            with open(f"/proc/{pid}/{name}", "rb", buffering=0) as fh:
                yield f"{name}=open" if name == "fd/0" or has_data(fh) else f"{name}=empty"
        except PermissionError:
            yield f"{name}=refused"

print("self", *look(os.getpid()), flush=True)
end = time.monotonic() + 120
while time.monotonic() < end:
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                argv = fh.read().split(b"\0")
            with open(f"/proc/{pid}/status") as fh:
                uid = next(line for line in fh if line.startswith("Uid:")).split()[1]
            # Before it has given up root it is root's process, closed to us anyway.
            if argv[0].endswith(b"novafabric-spool-forwarder") and uid == str(os.getuid()):
                print("forwarder", *look(pid), flush=True)
        except (OSError, StopIteration):
            continue
PY

log "starting the destination NATS server (TLS, token, JetStream)"
ctl sh -c "umask 077 && cd $P \
  && openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 2 -subj /CN=hub \
       -addext subjectAltName=DNS:hub -addext keyUsage=critical,keyCertSign,digitalSignature \
       -keyout hub.key -out hub.crt 2>/dev/null \
  && token=nf\$(openssl rand -hex 32) \
  && printf 'listen: \"0.0.0.0:4222\"\nhttp: \"0.0.0.0:8222\"\ntls { cert_file: \"$P/hub.crt\", key_file: \"$P/hub.key\" }\nauthorization { token: \"%s\" }\njetstream { store_dir: \"/data\" }\n' \"\$token\" > nats.conf \
  && chmod 0644 hub.crt \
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

# run_job <events> [hostile]: run a job of nova on c1 that puts <events> events in its spool,
# end it, and wait for the epilog. Sets SPOOL.
run_job() {
  local events="$1" how="${2:-plain}" job
  ctl sh -c 'rm -f /shared/work/release /shared/work/ready'
  job="$(compose exec -T -u nova -w /shared/work slurmctld sbatch --parsable -w c1 -o /shared/work/job.out \
    --wrap "exec python3 $P/job.py $events $how")"
  SPOOL="$BASE/$job"
  wait_for "job $job to write its events (see /shared/work/job.out)" ctl test -s /shared/work/ready
  [ "$(ctl cat /shared/work/ready)" = "2000 2000 700" ] \
    || die "the job did not run as nova in a directory of its own: $(ctl cat /shared/work/ready)"
  if compose exec -T -u munge c1 ls "$SPOOL" >/dev/null 2>&1; then
    die "another user can list the job's spool"
  fi
  ctl touch /shared/work/release
  wait_for "job $job to leave the queue" job_gone "$job"
  wait_for "c1 to be idle, not drained" node_idle
  on c1 cat "$SPOOL.epilog.log" >&2
}

# Segment files left in the last job's spool.
kept() { on c1 sh -c "ls $SPOOL/*.jsonl 2>/dev/null | wc -l"; }
logged() { on c1 grep -qE "$1" "$SPOOL.epilog.log" || die "the epilog's log does not say: $1"; }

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

log "case hostile: planted links and a FIFO, and a process that looks into the forwarder"
ctl cp "$P/env.good" "$P/epilog.env"
on c1 sh -c 'umask 077 && echo untouched > /etc/novafabric-victim'
before="$(hub_messages)"
compose exec -T -d -u nova c1 sh -c "exec python3 $P/spy.py > /shared/work/spy.log 2>&1"
run_job 3000 hostile
[ "$(on c1 sh -c 'cat /etc/novafabric-victim; stat -c "%u %a" /etc/novafabric-victim' | tr '\n' ' ')" = "untouched 0 600 " ] \
  || die "hostile: a file outside the spool changed"
on c1 test -p "$SPOOL/hpc-hub.pid" || die "hostile: root removed the job's FIFO"
logged "spool .*$SPOOL"
log "hostile: the destination got $(($(hub_messages) - before)) of 3000 events"
ctl sort /shared/work/spy.log | uniq -c >&2
on c1 pkill -f "^python3 $P/spy.py" || true
[ "$(ctl grep -c '^self environ=open mem=open maps=open fd/0=open$' /shared/work/spy.log)" = 1 ] \
  || die "hostile: the looking process does not work"
ctl grep -q '^forwarder ' /shared/work/spy.log || die "hostile: the forwarder was never seen as nova"
if ctl grep '^forwarder .*=open' /shared/work/spy.log; then
  die "hostile: the job's user can look into the forwarder"
fi

log "PASS: the epilog drains a job's spool, or keeps it and says so"
