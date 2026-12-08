#!/bin/sh
# NovaFabric Slurm Epilog — records the per-job NATS stream's state and stops the
# per-job leaf process. ALWAYS exits 0. Install: set Epilog=/path/to/epilog.sh in
# slurm.conf
#
# It drains nothing: the nats CLI has no flush command (it once called
# `nats stream flush`, which natscli rejects with "expected command but got
# flush"), and the leaf node that would hold undelivered events is started by
# novafabric-hpc-hub, which is future design. What it does instead is ask
# JetStream for the per-job stream's info (one `$JS.API.STREAM.INFO` request) and
# write the answer to epilog.log. No NovaFabric component creates that stream
# today, so the usual answer is JetStream's own "stream not found". The request
# assumes no JetStream domain (the shipped leaf template sets none).
#
# Environment variables (all optional, with defaults):
#   NOVAFABRIC_EPILOG_FLUSH_TIMEOUT  Wall-clock seconds the stream-info request may
#                                    take, connect included (default: 50). Stopping
#                                    the leaf takes up to 5 s more. The name is
#                                    historical: nothing is flushed.
#   NOVAFABRIC_SPOOL_BASE            Base directory for per-job spools (default: /tmp/novafabric)
#   NOVAFABRIC_HPC_STORAGE           Set to "lustre" to use Lustre-based spool path
#   LUSTRE_SPOOL_PATH                Lustre mount point (required if NOVAFABRIC_HPC_STORAGE=lustre)
#   NOVAFABRIC_CLUSTER_ID            Cluster identifier string (default: local)
#
# Exit codes: ALWAYS 0. A non-zero epilog exit causes Slurm to mark the node
# as failed (slurmctld drain), which is never the right response to a missing or
# slow evidence stream. Keep NOVAFABRIC_EPILOG_FLUSH_TIMEOUT + 5 s below Slurm's
# EpilogTimeout (or PrologEpilogTimeout): an epilog that times out drains the
# node too.

FLUSH_TIMEOUT="${NOVAFABRIC_EPILOG_FLUSH_TIMEOUT:-50}"
NOVAFABRIC_SPOOL_BASE="${NOVAFABRIC_SPOOL_BASE:-/tmp/novafabric}"
NOVAFABRIC_CLUSTER_ID="${NOVAFABRIC_CLUSTER_ID:-local}"

# Determine spool directory (must match prolog.sh logic)
if [ "${NOVAFABRIC_HPC_STORAGE}" = "lustre" ] && [ -n "${LUSTRE_SPOOL_PATH}" ]; then
    SPOOL_DIR="${LUSTRE_SPOOL_PATH}/${SLURM_CLUSTER_NAME:-cluster}/${SLURMD_NODENAME:-node}/${SLURM_JOB_ID}"
else
    SPOOL_DIR="${NOVAFABRIC_SPOOL_BASE}/${SLURM_JOB_ID}"
fi

log() {
    { echo "$(date -u +%FT%TZ) [epilog] $*" >> "${SPOOL_DIR}/epilog.log"; } 2>/dev/null || true
}

# Record the per-job stream's state — log the result but never fail
STREAM_NAME="novafabric-${SLURM_JOB_ID}"
if command -v nats > /dev/null 2>&1; then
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
        --timeout="${FLUSH_TIMEOUT}s" >> "${SPOOL_DIR}/epilog.log" 2>&1; } 2>/dev/null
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

# Stop the hpc-hub leaf node using the PID file
PID_FILE="${SPOOL_DIR}/hpc-hub.pid"
if [ -f "${PID_FILE}" ]; then
    HUB_PID=$(cat "${PID_FILE}" 2>/dev/null || true)
    if [ -n "${HUB_PID}" ]; then
        kill -TERM "${HUB_PID}" 2>/dev/null || true
        # Give it up to 5 seconds to shut down gracefully
        WAIT=0
        while kill -0 "${HUB_PID}" 2>/dev/null && [ "${WAIT}" -lt 5 ]; do
            sleep 1
            WAIT=$((WAIT + 1))
        done
        # Force kill if still running
        kill -KILL "${HUB_PID}" 2>/dev/null || true
    fi
    rm -f "${PID_FILE}" || true
fi

# ALWAYS exit 0 — never let telemetry failure drain the node
exit 0
