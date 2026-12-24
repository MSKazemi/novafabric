#!/bin/sh
# NovaFabric Slurm Prolog — initializes per-job evidence spool and NATS leaf node.
# Install: set Prolog=/path/to/prolog.sh and PrologFlags=Alloc in slurm.conf
#
# Environment variables (all optional, with defaults):
#   NOVAFABRIC_SPOOL_BASE       Base directory for per-job spools (default: /tmp/novafabric)
#   NOVAFABRIC_HPC_STORAGE      Set to "lustre" to use Lustre-based spool path
#   LUSTRE_SPOOL_PATH           Lustre mount point for spool (required if NOVAFABRIC_HPC_STORAGE=lustre)
#   NOVAFABRIC_HUB_ADDRESS      The NATS hub's leaf node listener (default: localhost:7422)
#   NOVAFABRIC_CLUSTER_ID       Cluster identifier string (default: local)
#   NOVAFABRIC_ENV              Runtime environment label (default: hpc)
#
# They are read from /etc/novafabric/env (NOVAFABRIC_ENV_FILE names another file),
# which the Ansible playbook writes: Slurm passes none of an operator's variables.
#
# Exit codes: ALWAYS 0. A non-zero prolog exit makes Slurm drain the node and
# requeue the job held, so a spool that cannot be created is reported on stderr
# and the job runs without one. (No `set -e`, for the same reason.)

# A syntax error in a sourced file ends the shell with a non-zero status, so the
# file is parsed first.
ENV_FILE="${NOVAFABRIC_ENV_FILE:-/etc/novafabric/env}"
if [ -f "${ENV_FILE}" ] && [ -r "${ENV_FILE}" ]; then
    if /bin/sh -n "${ENV_FILE}" 2>/dev/null; then
        . "${ENV_FILE}"
    else
        echo "[prolog] ${ENV_FILE} has a syntax error; not reading it" >&2
    fi
fi

NOVAFABRIC_SPOOL_BASE="${NOVAFABRIC_SPOOL_BASE:-/tmp/novafabric}"
NOVAFABRIC_HUB_ADDRESS="${NOVAFABRIC_HUB_ADDRESS:-localhost:7422}"
NOVAFABRIC_CLUSTER_ID="${NOVAFABRIC_CLUSTER_ID:-local}"
NOVAFABRIC_ENV="${NOVAFABRIC_ENV:-hpc}"

# Determine spool directory
if [ "${NOVAFABRIC_HPC_STORAGE}" = "lustre" ] && [ -n "${LUSTRE_SPOOL_PATH}" ]; then
    SPOOL_DIR="${LUSTRE_SPOOL_PATH}/${SLURM_CLUSTER_NAME:-cluster}/${SLURMD_NODENAME:-node}/${SLURM_JOB_ID}"
else
    SPOOL_DIR="${NOVAFABRIC_SPOOL_BASE}/${SLURM_JOB_ID}"
fi

if ! mkdir -p "${SPOOL_DIR}"; then
    echo "[prolog] cannot create ${SPOOL_DIR}; job ${SLURM_JOB_ID} runs without a NovaFabric spool" >&2
    exit 0
fi

# As in epilog.sh: Slurm runs the prolog as root and the spool sits under a shared
# base (/tmp by default), so the spool is used only when it is a real directory
# owned by the prolog's own user, and so are the files written into it.
SPOOL_OK=""
if [ -d "${SPOOL_DIR}" ] && [ ! -L "${SPOOL_DIR}" ] && [ -O "${SPOOL_DIR}" ]; then
    SPOOL_OK=1
fi
if [ -z "${SPOOL_OK}" ]; then
    echo "[prolog] ${SPOOL_DIR} is not a directory owned by this user; not using it" >&2
    exit 0
fi

# True when $1 is absent, or a file of this user that is not a symbolic link
usable() {
    if [ ! -L "$1" ] && { [ ! -e "$1" ] || [ -O "$1" ]; }; then
        return 0
    fi
    echo "[prolog] $1 is not a file owned by this user; not writing it" >&2
    return 1
}
CONF_FILE="${SPOOL_DIR}/novafabric-job.conf"
LOG_FILE="${SPOOL_DIR}/hpc-hub.log"
PID_FILE="${SPOOL_DIR}/hpc-hub.pid"

# Write per-job configuration file
if usable "${CONF_FILE}"; then
    cat > "${CONF_FILE}" <<CONF
job_id=${SLURM_JOB_ID}
cluster_id=${NOVAFABRIC_CLUSTER_ID}
node_id=${SLURMD_NODENAME:-unknown}
hub_address=${NOVAFABRIC_HUB_ADDRESS}
spool_dir=${SPOOL_DIR}
env=${NOVAFABRIC_ENV}
CONF
fi

# Export spool path for child processes
export NOVAFABRIC_JOB_SPOOL="${SPOOL_DIR}"

# Start novafabric-hpc-hub leaf node if the binary is available. The epilog finds it
# by the PID file, so without a usable log and PID file it is not started.
if command -v novafabric-hpc-hub > /dev/null 2>&1 \
    && usable "${LOG_FILE}" && usable "${PID_FILE}"; then
    novafabric-hpc-hub \
        --job-id "${SLURM_JOB_ID}" \
        --spool "${SPOOL_DIR}" \
        --hub "${NOVAFABRIC_HUB_ADDRESS}" \
        --cluster-id "${NOVAFABRIC_CLUSTER_ID}" \
        > "${LOG_FILE}" 2>&1 &
    HUB_PID=$!
    echo "${HUB_PID}" > "${PID_FILE}"
fi

exit 0
