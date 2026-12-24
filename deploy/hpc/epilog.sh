#!/bin/sh
# NovaFabric Slurm Epilog — drains the job's event spool into the evidence stream
# (bounded), records the per-job NATS stream's state, and stops the per-job leaf
# process. ALWAYS exits 0. Install: set Epilog=/path/to/epilog.sh in slurm.conf
#
# The drain runs novafabric-spool-forwarder --drain-until-empty on the job's
# spool before the leaf is stopped. It forwards what is there, stops at a pass or
# wall-clock limit, and never deletes the spool: events it did not forward stay in
# it, and epilog.log says so. If the hub is unreachable the drain fails and the spool
# is kept whole. If the forwarder binary is not installed the drain is skipped and
# logged. One forwarder drains a spool at a time: when the nodes of a job share one
# (NOVAFABRIC_SPOOL_BASE on shared storage), the other nodes' drains stop at once.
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
#   NOVAFABRIC_SPOOL_BASE            Base directory for per-job spools (default: /tmp/novafabric).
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
#   NOVAFABRIC_SPOOL_FORWARDER       Forwarder binary (default: novafabric-spool-forwarder).
#
# Exit codes: ALWAYS 0. A non-zero epilog exit causes Slurm to mark the node
# as failed (slurmctld drain), which is never the right response to a missing or
# slow evidence stream. The epilog can take up to NOVAFABRIC_EPILOG_FLUSH_TIMEOUT +
# NOVAFABRIC_EPILOG_DRAIN_TIMEOUT + 15 s (105 s with the defaults), so keep that sum
# below Slurm's EpilogTimeout (or PrologEpilogTimeout): an epilog that times out
# drains the node too.

# The settings file, as in prolog.sh: both must compute the same spool directory.
ENV_FILE="${NOVAFABRIC_ENV_FILE:-/etc/novafabric/env}"
if [ -f "${ENV_FILE}" ] && [ -r "${ENV_FILE}" ]; then
    if /bin/sh -n "${ENV_FILE}" 2>/dev/null; then
        . "${ENV_FILE}"
    else
        echo "[epilog] ${ENV_FILE} has a syntax error; not reading it" >&2
    fi
fi

FLUSH_TIMEOUT="${NOVAFABRIC_EPILOG_FLUSH_TIMEOUT:-50}"
NOVAFABRIC_SPOOL_BASE="${NOVAFABRIC_SPOOL_BASE:-/tmp/novafabric}"
NOVAFABRIC_CLUSTER_ID="${NOVAFABRIC_CLUSTER_ID:-local}"

# Determine spool directory (must match prolog.sh logic)
if [ "${NOVAFABRIC_HPC_STORAGE}" = "lustre" ] && [ -n "${LUSTRE_SPOOL_PATH}" ]; then
    SPOOL_DIR="${LUSTRE_SPOOL_PATH}/${SLURM_CLUSTER_NAME:-cluster}/${SLURMD_NODENAME:-node}/${SLURM_JOB_ID}"
else
    SPOOL_DIR="${NOVAFABRIC_SPOOL_BASE}/${SLURM_JOB_ID}"
fi

# Slurm runs the epilog as root, and the spool sits under a shared base (/tmp by
# default) where another user can create the job's directory first. So the spool
# is used only when it is a real directory owned by the epilog's own user, as
# the prolog creates it; otherwise root would append to whatever file a planted
# epilog.log symlink names, and signal whatever PID a planted hpc-hub.pid holds.
SPOOL_OK=""
if [ -d "${SPOOL_DIR}" ] && [ ! -L "${SPOOL_DIR}" ] && [ -O "${SPOOL_DIR}" ]; then
    SPOOL_OK=1
elif [ -e "${SPOOL_DIR}" ] || [ -L "${SPOOL_DIR}" ]; then
    echo "[epilog] ${SPOOL_DIR} is not a directory owned by this user; not using it" >&2
fi
LOG_FILE="${SPOOL_DIR}/epilog.log"
LOG_OK=""
if [ -n "${SPOOL_OK}" ] && [ ! -L "${LOG_FILE}" ] && { [ ! -e "${LOG_FILE}" ] || [ -O "${LOG_FILE}" ]; }; then
    LOG_OK=1
fi

log() {
    [ -n "${LOG_OK}" ] || return 0
    { echo "$(date -u +%FT%TZ) [epilog] $*" >> "${LOG_FILE}"; } 2>/dev/null || true
}

# Record the per-job stream's state — log the result but never fail. The answer
# only goes to epilog.log, so without a usable log there is no request.
STREAM_NAME="novafabric-${SLURM_JOB_ID}"
if [ -z "${LOG_OK}" ]; then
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
FORWARDER="${NOVAFABRIC_SPOOL_FORWARDER:-novafabric-spool-forwarder}"
# A value such as "40s" or "08" in the arithmetic below ends a POSIX shell with a
# non-zero status: the drain never runs and Slurm drains the node.
case "${DRAIN_TIMEOUT}" in
    *[!0-9]*|0*)
        log "NOVAFABRIC_EPILOG_DRAIN_TIMEOUT=${DRAIN_TIMEOUT} is not a whole number of seconds; using 40"
        DRAIN_TIMEOUT=40
        ;;
esac
if [ -z "${SPOOL_OK}" ] || [ -z "${LOG_OK}" ]; then
    :  # no usable spool, or no log to write to: the redirect below would never run
elif ! command -v "${FORWARDER}" > /dev/null 2>&1; then
    log "${FORWARDER} not found; the spool at ${SPOOL_DIR} was not drained (kept)"
else
    CAP=""
    if command -v timeout > /dev/null 2>&1; then
        CAP="timeout -k 5 $((DRAIN_TIMEOUT + 10))"
    fi
    # Its own stderr (slog) goes to epilog.log; the forwarder never deletes the spool.
    { ${CAP} "${FORWARDER}" --spool "${SPOOL_DIR}" --drain-until-empty \
        --max-passes "${DRAIN_PASSES}" --drain-timeout "${DRAIN_TIMEOUT}s" \
        >> "${LOG_FILE}" 2>&1; } 2>/dev/null
    rc=$?
    case "${rc}" in
        0) log "spool ${SPOOL_DIR} drained"
           # A forwarder up to v0.123.0 exits 0 without a word about these.
           ls "${SPOOL_DIR}" | grep -Eq '\.jsonl\.(staged|tmp)$' &&
               log "but it holds *.jsonl.staged or *.jsonl.tmp files, which can be unsent events; kept" ;;
        3) log "spool ${SPOOL_DIR} not empty after the drain limits; kept for a later drain (or it holds *.unreadable or *.jsonl.staged files)" ;;
        4) log "another forwarder is draining spool ${SPOOL_DIR}; not drained here, kept" ;;
        124|143|137) log "spool drain gave up after ${DRAIN_TIMEOUT} s; spool ${SPOOL_DIR} kept" ;;
        *) log "spool drain failed: exit ${rc}; spool ${SPOOL_DIR} kept" ;;
    esac
fi

# Stop the hpc-hub leaf node using the PID file
PID_FILE="${SPOOL_DIR}/hpc-hub.pid"
if [ -n "${SPOOL_OK}" ] && [ -f "${PID_FILE}" ] && [ ! -L "${PID_FILE}" ] && [ -O "${PID_FILE}" ]; then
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
        log "pid ${HUB_PID} in hpc-hub.pid is not novafabric-hpc-hub; not signalled"
    fi
    rm -f "${PID_FILE}" || true
fi

# ALWAYS exit 0 — never let telemetry failure drain the node
exit 0
