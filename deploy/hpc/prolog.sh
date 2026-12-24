#!/bin/sh
# NovaFabric Slurm Prolog — initializes per-job evidence spool and NATS leaf node.
# Install: set Prolog=/path/to/prolog.sh and PrologFlags=Alloc in slurm.conf
#
# Layout, for job 4242 of user alice:
#   <base>/                 root, not writable by anybody else (0711 when created here)
#   <base>/4242/            alice, 0700: the job writes its events here
#   <base>/4242.conf        root: the job's settings
#   <base>/4242.hub.log     root: output of the leaf process
#   <base>/4242.hub.pid     root: its PID
#   <base>/4242.epilog.log  root: written by epilog.sh
# Slurm runs this script as root, so it never opens, writes or removes anything inside
# the job's directory: its user can put a link or a FIFO there.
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

NOVAFABRIC_HUB_ADDRESS="${NOVAFABRIC_HUB_ADDRESS:-localhost:7422}"
NOVAFABRIC_CLUSTER_ID="${NOVAFABRIC_CLUSTER_ID:-local}"
NOVAFABRIC_ENV="${NOVAFABRIC_ENV:-hpc}"

# --- same in prolog.sh and epilog.sh ---
SELF=$(id -u)
if [ "${NOVAFABRIC_HPC_STORAGE}" = "lustre" ] && [ -n "${LUSTRE_SPOOL_PATH}" ]; then
    BASE="${LUSTRE_SPOOL_PATH%/}/${SLURM_CLUSTER_NAME:-cluster}/${SLURMD_NODENAME:-node}"
else
    BASE="${NOVAFABRIC_SPOOL_BASE:-/tmp/novafabric}"
    BASE="${BASE%/}"
fi

# True when $1 is a plain number, as a job id and a user id are.
is_number() {
    case "$1" in ''|*[!0-9]*) return 1 ;; esac
}

# Go to the spool base and stay there, or say why not in WHY. Only this script's user (root)
# may be able to create, rename or replace anything in it, or in the path that leads to it:
# otherwise a user could put another directory, or a link, in the place of a job's spool.
enter_base() {
    cd "${BASE}" 2>/dev/null || { WHY="it cannot be opened"; return 1; }
    if [ "$(pwd -P)" != "${BASE}" ]; then
        WHY="it is not an absolute path free of symbolic links (it is $(pwd -P))"
        return 1
    fi
    at="${BASE}"
    entry=.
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
                case "${entry}:${meta#* }" in
                    .:*) WHY="other users can write to it"; return 1 ;;
                    *:[1357]???) ;;
                    *) WHY="other users can write to ${at}"; return 1 ;;
                esac ;;
        esac
        [ "${at}" != / ] || return 0
        at="${at%/*}"
        at="${at:-/}"
        entry="${at}"
    done
}
# --- end of the common part ---

JOB_UID="${SLURM_JOB_UID}"
SPOOL_DIR="${BASE}/${SLURM_JOB_ID}"

no_spool() {
    echo "[prolog] no spool at ${SPOOL_DIR}: $1; job ${SLURM_JOB_ID} runs without a NovaFabric spool" >&2
    exit 0
}

is_number "${SLURM_JOB_ID}" || no_spool "SLURM_JOB_ID is not a number"
is_number "${JOB_UID}" || no_spool "SLURM_JOB_UID is not a number"

umask 022
if [ ! -d "${BASE}" ]; then
    # Users pass through the base to their own directory; they cannot list it. Not `mkdir -p`
    # for the last step: it would take over what a user has just put there.
    mkdir -p "${BASE%/*}/"
    mkdir -m 0711 "${BASE}" || [ -d "${BASE}" ] || no_spool "cannot create ${BASE}"
fi
enter_base || no_spool "${BASE} is not used: ${WHY}"
umask 077

# From here on every path is relative to the base, in which only root can change an entry.
JOB="./${SLURM_JOB_ID}"

# True when the job's directory is there and belongs to the job's user: the job was
# requeued, or the base is shared and another of its nodes made the directory.
ours() {
    [ ! -L "${JOB}" ] && [ -d "${JOB}" ] && [ "$(stat -c %u "${JOB}")" = "${JOB_UID}" ]
}

if ! ours; then
    # What an earlier prolog made for root, or what another job with this id left, may hold
    # unsent events: it is moved aside. An empty one of root's is a directory that another
    # node's prolog is just giving to the user. (`ours` again, because it may have by now.)
    if [ -e "${JOB}" ] || [ -L "${JOB}" ]; then
        if [ ! -L "${JOB}" ] && [ "$(stat -c %u "${JOB}")" = "${SELF}" ] && [ -z "$(ls -A "${JOB}")" ]; then
            chmod 0700 "${JOB}"
        elif ! ours; then
            KEPT="${JOB}.kept.$(date +%s).$$"
            mv "${JOB}" "${KEPT}" || no_spool "cannot move aside what is there"
            echo "[prolog] ${SPOOL_DIR} was not this job's; kept as ${BASE}/${KEPT#./}" >&2
        fi
    fi
    [ -d "${JOB}" ] || mkdir -m 0700 "${JOB}" 2>/dev/null
    chown -h "${JOB_UID}" "${JOB}" 2>/dev/null
    if ! ours; then
        rmdir "${JOB}" 2>/dev/null
        no_spool "cannot create it for user ${JOB_UID}"
    fi
fi

# Write per-job configuration file (no secrets; the job may read it)
(umask 022 && cat > "${JOB}.conf") <<CONF
job_id=${SLURM_JOB_ID}
cluster_id=${NOVAFABRIC_CLUSTER_ID}
node_id=${SLURMD_NODENAME:-unknown}
hub_address=${NOVAFABRIC_HUB_ADDRESS}
spool_dir=${SPOOL_DIR}
env=${NOVAFABRIC_ENV}
CONF

# Start novafabric-hpc-hub leaf node if the binary is available. The epilog finds it
# by the PID file. It runs as root, so it is not told the job's directory.
if command -v novafabric-hpc-hub > /dev/null 2>&1; then
    novafabric-hpc-hub \
        --job-id "${SLURM_JOB_ID}" \
        --hub "${NOVAFABRIC_HUB_ADDRESS}" \
        --cluster-id "${NOVAFABRIC_CLUSTER_ID}" \
        > "${JOB}.hub.log" 2>&1 &
    HUB_PID=$!
    echo "${HUB_PID}" > "${JOB}.hub.pid"
fi

exit 0
