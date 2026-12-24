#!/bin/sh
# NovaFabric Slurm Epilog — drains the job's event spool into the evidence stream
# (bounded), records the per-job NATS stream's state, and stops the per-job leaf
# process. ALWAYS exits 0. Install: set Epilog=/path/to/epilog.sh in slurm.conf
#
# The drain runs novafabric-spool-forwarder --drain-until-empty on the job's
# spool before the leaf is stopped. It forwards what is there, stops at a pass or
# wall-clock limit, and never deletes the spool: events it did not forward stay in
# it, and the log, <base>/<job id>.epilog.log, says so. If the hub is unreachable the drain
# fails and the spool is kept whole. If the forwarder binary is not installed the drain is
# skipped and logged. One forwarder drains a spool at a time: when the nodes of a job share
# one (NOVAFABRIC_SPOOL_BASE on shared storage), the other nodes' drains stop at once.
#
# The spool belongs to the job's user (see prolog.sh for the layout), who can put a link, a
# FIFO or a forged checkpoint there. So this script, which Slurm runs as root, opens, writes
# and removes nothing inside the job's directory, and the forwarder becomes that user before
# it touches the spool (--run-as). It has the node's NATS password from NOVA_NATS_URL, which
# the user must not learn: with it they could read other jobs' events and forge
# acknowledgements. Do not replace --run-as with setpriv, su or sudo in front of the
# forwarder: the user could then read the password from its memory.
#
# The stream-info request is the other half. The nats CLI has no flush command (it once
# called `nats stream flush`, which natscli rejects with "expected command but got
# flush"), so the request only asks JetStream for the per-job stream's info
# (one `$JS.API.STREAM.INFO` request) and writes the answer to epilog.log. No
# NovaFabric component creates that stream today, so the usual answer is JetStream's
# own "stream not found". The request assumes no JetStream domain (the shipped leaf
# template sets none).
#
# Environment variables (all optional, with defaults):
#   NOVAFABRIC_EPILOG_FLUSH_TIMEOUT  Wall-clock seconds the stream-info request may
#                                    take, connect included (default: 50). Stopping
#                                    the leaf takes up to 5 s more. The name is
#                                    historical: nothing is flushed.
#   NOVAFABRIC_SPOOL_BASE            Base directory for per-job spools (default:
#                                    /var/spool/novafabric-jobs; up to v0.123.0 /tmp/novafabric).
#                                    Keep it local to the node: the path below it holds no
#                                    node name.
#   NOVAFABRIC_HPC_STORAGE           Set to "lustre" to use Lustre-based spool path
#   LUSTRE_SPOOL_PATH                Lustre mount point (required if NOVAFABRIC_HPC_STORAGE=lustre)
#   NOVAFABRIC_CLUSTER_ID            Cluster identifier string (default: local)
#   NOVAFABRIC_EPILOG_DRAIN_TIMEOUT  Wall-clock seconds the spool drain may take (default: 40;
#                                    a whole number, anything else means the default).
#                                    The forwarder checks it between passes of up to 1000
#                                    events; a hard kill follows 10 s later. It saves its
#                                    position about once a second, so a killed drain keeps
#                                    what it sent.
#   NOVAFABRIC_EPILOG_DRAIN_PASSES   Most drain passes (default: 100).
#   NOVAFABRIC_EPILOG_DRAIN_MAX_BYTES  Most bytes of events sent for one job on one node
#                                    (default: 268435456, 256 MiB; 0: no limit). All users
#                                    share the hub's stream. Not applied to root's jobs.
#   NOVAFABRIC_SPOOL_FORWARDER       Forwarder binary (default: novafabric-spool-forwarder).
#   NOVA_NATS_URL, NOVAFABRIC_SPOOL_NATS_CA, _STREAM, _SUBJECT, _HUB_DOMAIN and
#   _CREATE_STREAM                   The forwarder's settings. The job's user must be able to
#                                    read the certificate file (_NATS_CA).
#
# Exit codes: ALWAYS 0. A non-zero epilog exit causes Slurm to mark the node
# as failed (slurmctld drain), which is never the right response to a missing or
# slow evidence stream. The epilog can take up to NOVAFABRIC_EPILOG_FLUSH_TIMEOUT +
# NOVAFABRIC_EPILOG_DRAIN_TIMEOUT + 43 s (133 s with the defaults), so keep that sum
# below Slurm's EpilogTimeout (or PrologEpilogTimeout): an epilog that times out
# drains the node too.

TAG=epilog
# --- same in prolog.sh and epilog.sh ---
# Tell the operator, on stderr and in syslog (tag "novafabric"). Slurm logs what a prolog or an
# epilog that exits 0 prints only at debug2. A syslog that does not take the message within
# 2 s, or a node without `logger` or `timeout`, is left out for the rest of this run.
SYSLOG=""
if command -v logger > /dev/null 2>&1 && command -v timeout > /dev/null 2>&1; then
    SYSLOG="timeout -k 1 2 logger -t novafabric -p daemon.warning --"
fi
say() {
    echo "[${TAG}] $*" >&2
    [ -z "${SYSLOG}" ] || ${SYSLOG} "[${TAG}] $*" < /dev/null > /dev/null 2>&1 || SYSLOG=""
}

# The settings file; both scripts must compute the same spool directory from it. A syntax
# error in a sourced file ends the shell with a non-zero status, so it is parsed first.
ENV_FILE="${NOVAFABRIC_ENV_FILE:-/etc/novafabric/env}"
if [ -f "${ENV_FILE}" ] && [ -r "${ENV_FILE}" ]; then
    if /bin/sh -n "${ENV_FILE}" 2>/dev/null; then
        . "${ENV_FILE}"
    else
        say "${ENV_FILE} has a syntax error; not reading it"
    fi
fi

SELF=$(id -u)
if [ "${NOVAFABRIC_HPC_STORAGE}" = "lustre" ] && [ -n "${LUSTRE_SPOOL_PATH}" ]; then
    BASE="${LUSTRE_SPOOL_PATH%/}/${SLURM_CLUSTER_NAME:-cluster}/${SLURMD_NODENAME:-node}"
else
    BASE="${NOVAFABRIC_SPOOL_BASE:-/var/spool/novafabric-jobs}"
    BASE="${BASE%/}"
fi

# True when $1 is a plain number, as a job id and a user id are.
is_number() {
    case "$1" in ''|*[!0-9]*) return 1 ;; esac
}

# Every command that touches a job's directory runs under this limit: its user can mount a
# filesystem there that never answers (FUSE).
LIMIT=""
if command -v timeout > /dev/null 2>&1; then
    LIMIT="timeout -k 1 5"
fi

# Go to directory $1, the spool base or one above it, and stay there, or say why not in WHY.
# Only this script's user (root) may be able to create, rename or replace anything in the
# base, or in the path that leads to it: otherwise a user could put another directory, or a
# link, in the place of a job's spool. CLOSED names a directory that keeps users out.
enter() {
    cd "$1" 2>/dev/null || { WHY="$1 cannot be opened"; return 1; }
    if [ "$(pwd -P)" != "$1" ]; then
        WHY="$1 is not an absolute path free of symbolic links (it is $(pwd -P))"
        return 1
    fi
    at="$1"
    entry=.
    CLOSED=""
    while :; do
        meta=$(stat -c '%u %a' "${entry}" 2>/dev/null) || { WHY="${at} cannot be checked"; return 1; }
        case "${meta%% *}" in
            0|"${SELF}") ;;
            *) WHY="${at} belongs to user ${meta%% *}"; return 1 ;;
        esac
        case "${meta#* }" in
            *[2367]?|*[2367])
                # In a sticky directory such as /tmp others cannot rename our entry. In the
                # base itself they could still create a job's directory before we do.
                case "${at}:${meta#* }" in
                    "${BASE}":*) WHY="other users can write to it"; return 1 ;;
                    *:[1357]???) ;;
                    *) WHY="other users can write to ${at}"; return 1 ;;
                esac ;;
        esac
        case "${meta}" in
            *[02468]) CLOSED="${at}" ;;
        esac
        [ "${at}" != / ] || return 0
        at="${at%/*}"
        at="${at:-/}"
        entry="${at}"
    done
}

# Look at a job's directory, from inside the base. FOUND is "nothing", "directory", "file" (or
# a link, or any other thing) or a phrase that says why it is not to be touched; OWNER is the
# user it belongs to. On another device than the base it is a mount, which can report any
# owner it likes. The pipe ends with the `rc` line: a stat that hangs in the kernel outlives
# its SIGKILL and would keep a plain $(stat ...) waiting.
look() {
    # shellcheck disable=SC2046  # split into words: mode, owner, device, "rc", status
    set -- $({ LC_ALL=C ${LIMIT} stat -c '%f %u %d' "$1" 2>&1; echo "rc $?"; } | sed '/^rc /q')
    OWNER=""
    case "$*" in
        "$1 $2 $(stat -c %d .) rc 0")
            OWNER="$2"
            case "$1" in
                4???) FOUND="directory" ;;
                *) FOUND="file" ;;
            esac ;;
        *" rc 0") FOUND="another filesystem is mounted on it" ;;
        *"No such file or directory rc 1"|*"Not a directory rc 1") FOUND="nothing" ;;
        *" rc 1") FOUND="it cannot be read" ;;
        *) FOUND="it did not answer within 5 s" ;;
    esac
}
# --- end of the common part ---

FLUSH_TIMEOUT="${NOVAFABRIC_EPILOG_FLUSH_TIMEOUT:-50}"

JOB_UID="${SLURM_JOB_UID}"
SPOOL_DIR="${BASE}/${SLURM_JOB_ID}"
umask 077

if ! is_number "${SLURM_JOB_ID}" || ! is_number "${JOB_UID}"; then
    say "SLURM_JOB_ID or SLURM_JOB_UID is not a number; nothing done"
    exit 0
fi

# The job may have started before the base was moved out of /tmp, or its script still names the
# old path, which any user can make again. A subshell: it changes nothing.
(
    [ "${BASE}" != /tmp/novafabric ] && cd /tmp 2>/dev/null || exit 0
    look "./novafabric/${SLURM_JOB_ID}"
    case "${FOUND}" in
        nothing) exit 0 ;;
        directory) FOUND="of user ${OWNER}" ;;
    esac
    say "job ${SLURM_JOB_ID} has a spool in the old base, /tmp/novafabric/${SLURM_JOB_ID} (${FOUND});" \
        "it was not drained, and is kept (deploy/hpc/README.md, \"Moving an existing install out of /tmp\")"
)

[ -d "${BASE}" ] || exit 0  # the prolog made no spool on this node
if ! enter "${BASE}"; then
    say "${BASE} is not used: ${WHY}; the spool of job ${SLURM_JOB_ID} was not drained"
    exit 0
fi

# From here on every path is relative to the base, in which only root can change an entry.
JOB="./${SLURM_JOB_ID}"
LOG_FILE="${JOB}.epilog.log"
look "${JOB}"
LOG_OK=1
case "${FOUND}" in
    nothing|file) LOG_OK="" ;;  # no spool, no log
esac

# A disk without a free inode takes no new log. A command whose output goes to a file that cannot
# be opened does not run, so the drain gets another place for it.
if [ -n "${LOG_OK}" ] && ! (: >> "${LOG_FILE}") 2>/dev/null; then
    say "${BASE}/${LOG_FILE#./} cannot be written; the drain goes on without it"
    LOG_FILE=/dev/null
fi

# For a drain that failed: one line for syslog as well, since nobody reads the log of every job.
# (log itself tells syslog when there is no log file.)
fail() {
    log "$*"
    [ "${LOG_FILE}" = /dev/null ] || say "job ${SLURM_JOB_ID}: $* (see ${BASE}/${LOG_FILE#./})"
}

log() {
    [ -n "${LOG_OK}" ] || return 0
    [ "${LOG_FILE}" != /dev/null ] &&
        { echo "$(date -u +%FT%TZ) [epilog] $*" >> "${LOG_FILE}"; } 2>/dev/null ||
        say "job ${SLURM_JOB_ID}: $*"
}

# Record the per-job stream's state — log the result but never fail. The answer
# only goes to epilog.log, so without a usable log there is no request.
STREAM_NAME="novafabric-${SLURM_JOB_ID}"
if [ -z "${LOG_OK}" ] || [ "${LOG_FILE}" = /dev/null ]; then
    :
elif command -v nats > /dev/null 2>&1; then
    log "info of ${STREAM_NAME} at job end (no drain: the nats CLI has no flush command)"
    # One request, bounded by the wall clock when `timeout` exists (coreutils or
    # busybox): nats --timeout bounds only the wait for a reply, not the connect.
    CAP=""
    if command -v timeout > /dev/null 2>&1; then
        CAP="timeout -k 2 ${FLUSH_TIMEOUT}"
    fi
    # The outer 2>/dev/null only hides the shell's own error when epilog.log
    # cannot be opened; nats' stderr still goes to the log.
    { ${CAP} nats request --raw "\$JS.API.STREAM.INFO.${STREAM_NAME}" "" \
        --timeout="${FLUSH_TIMEOUT}s" >> "${LOG_FILE}" 2>&1; } 2>/dev/null
    rc=$?
    # 124: coreutils timeout; 143: busybox timeout (SIGTERM); 137: killed by -k
    if [ "${rc}" -eq 124 ] || [ "${rc}" -eq 143 ] || [ "${rc}" -eq 137 ]; then
        log "stream info for ${STREAM_NAME} gave up after ${FLUSH_TIMEOUT} s"
    elif [ "${rc}" -ne 0 ]; then
        log "stream info for ${STREAM_NAME} failed: exit ${rc}"
    fi
else
    log "nats CLI not found; not recording the state of ${STREAM_NAME}"
fi

# True while PID $1 is a running novafabric-hpc-hub (argv[0], as the prolog starts
# it). The PID file outlives the process: novafabric-hpc-hub is future design and
# exits at once, so by job end its PID may belong to any other process. Without
# /proc the answer is "no", and nothing is signalled.
is_hub() {
    argv0=$(tr '\000' '\n' < "/proc/$1/cmdline" 2>/dev/null | head -n 1)
    [ "${argv0##*/}" = "novafabric-hpc-hub" ]
}

# Drain the job's spool into the evidence stream before the leaf is stopped below.
# Bounded by passes and a wall-clock limit; the forwarder never deletes the spool.
DRAIN_TIMEOUT="${NOVAFABRIC_EPILOG_DRAIN_TIMEOUT:-40}"
DRAIN_PASSES="${NOVAFABRIC_EPILOG_DRAIN_PASSES:-100}"
DRAIN_MAX_BYTES="${NOVAFABRIC_EPILOG_DRAIN_MAX_BYTES:-268435456}"
FORWARDER="${NOVAFABRIC_SPOOL_FORWARDER:-novafabric-spool-forwarder}"
# A value such as "40s" or "08" in the arithmetic below ends a POSIX shell with a
# non-zero status: the drain never runs and Slurm drains the node.
case "${DRAIN_TIMEOUT}" in
    *[!0-9]*|0*)
        log "NOVAFABRIC_EPILOG_DRAIN_TIMEOUT=${DRAIN_TIMEOUT} is not a whole number of seconds; using 40"
        DRAIN_TIMEOUT=40
        ;;
esac
FWD=$(command -v "${FORWARDER}" 2>/dev/null)

CAP=""
if command -v timeout > /dev/null 2>&1; then
    CAP="timeout -k 5 $((DRAIN_TIMEOUT + 10))"
fi
AS_USER=""
if [ "${JOB_UID}" != "${SELF}" ]; then
    # A user who has been removed since the job started has no groups to look up.
    IDS=$(${CAP:+timeout -k 1 1} id -G "+${JOB_UID}" 2>/dev/null | tr ' ' ',')
    AS_USER="--run-as ${JOB_UID}:${IDS:-65534} --max-drain-bytes ${DRAIN_MAX_BYTES}"
fi

if [ -z "${LOG_OK}" ]; then
    :  # no spool
elif [ "${FOUND}" != directory ]; then
    log "spool ${SPOOL_DIR} is not used: ${FOUND}; not drained, kept"
elif [ "${OWNER}" != "${JOB_UID}" ]; then
    log "spool ${SPOOL_DIR} belongs to user ${OWNER}, not to the job's user ${JOB_UID}; not drained, kept"
elif [ -z "${FWD}" ]; then
    log "${FORWARDER} not found; the spool at ${SPOOL_DIR} was not drained (kept)"
elif [ -n "${AS_USER}" ] && [ -z "${CAP}" ]; then
    # The user can stop the forwarder; an epilog that then never ends drains the node.
    log "timeout (coreutils) not found; the spool at ${SPOOL_DIR} was not drained (kept)"
else
    # Its own stderr (slog) goes to the log; the forwarder never deletes the spool. The shell
    # writes its PID there and then becomes the forwarder. A large stack limit would give each of
    # its threads a stack of that size, which counts toward the memory limit of --run-as.
    { ${CAP} /bin/sh -c 'echo "forwarder pid $$"; ulimit -S -s 8192; exec "$@"' sh "${FWD}" --spool "${SPOOL_DIR}" ${AS_USER} --drain-until-empty \
        --max-passes "${DRAIN_PASSES}" --drain-timeout "${DRAIN_TIMEOUT}s" \
        >> "${LOG_FILE}" 2>&1; } 2>/dev/null
    rc=$?
    case "${rc}" in
        0) log "spool ${SPOOL_DIR} drained"
           # A forwarder up to v0.123.0 exits 0 without a word about these. (One that knows
           # --run-as exits 3, and the user's directory is not for root to list.)
           [ -z "${AS_USER}" ] && ls "${JOB}" |
               grep -Eq '\.jsonl\.(staged|tmp)$' &&
               log "but it holds *.jsonl.staged or *.jsonl.tmp files, which can be unsent events; kept" ;;
        3) log "spool ${SPOOL_DIR} not empty after the drain limits; kept for a later drain (or it holds *.unreadable or *.jsonl.staged files)" ;;
        4) log "another forwarder is draining spool ${SPOOL_DIR}; not drained here, kept" ;;
        124|143|137)
            fail "spool drain gave up after ${DRAIN_TIMEOUT} s; spool ${SPOOL_DIR} kept"
            # A process that waits for a filesystem inside the kernel outlives its SIGKILL.
            PID=$(sed -n 's/^forwarder pid \([0-9][0-9]*\)$/\1/p' "${LOG_FILE}" | tail -n 1)
            [ ! -d "/proc/${PID:-none}" ] || sleep 1
            STATE=$(sed -n 's/^State:[^A-Z]*//p' "/proc/${PID:-none}/status" 2>/dev/null)
            case "${STATE}" in
                ''|Z*|X*) ;;
                *) log "forwarder ${PID} is still running, state ${STATE}: SIGKILL did not end it" ;;
            esac ;;
        *) fail "spool drain failed: exit ${rc}; spool ${SPOOL_DIR} kept" ;;
    esac
fi

# Stop the hpc-hub leaf node using the PID file
PID_FILE="${JOB}.hub.pid"
if [ -f "${PID_FILE}" ]; then
    HUB_PID=$(cat "${PID_FILE}" 2>/dev/null || true)
    case "${HUB_PID}" in
        ''|*[!0-9]*) HUB_PID="" ;;  # digits only: kill reads "-1" as every process
    esac
    if [ -n "${HUB_PID}" ] && is_hub "${HUB_PID}"; then
        kill -TERM "${HUB_PID}" 2>/dev/null || true
        # Give it up to 5 seconds to shut down gracefully
        WAIT=0
        while is_hub "${HUB_PID}" && [ "${WAIT}" -lt 5 ]; do
            sleep 1
            WAIT=$((WAIT + 1))
        done
        # Force kill only if it is still the hub
        if is_hub "${HUB_PID}"; then
            kill -KILL "${HUB_PID}" 2>/dev/null || true
        fi
    elif [ -n "${HUB_PID}" ]; then
        log "pid ${HUB_PID} in ${PID_FILE#./} is not novafabric-hpc-hub; not signalled"
    fi
    rm -f "${PID_FILE}" || true
fi

# ALWAYS exit 0 — never let telemetry failure drain the node
exit 0
