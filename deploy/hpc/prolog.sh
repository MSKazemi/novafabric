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
#   NOVAFABRIC_SPOOL_BASE       Base directory for per-job spools (default:
#                               /var/spool/novafabric-jobs; up to v0.122.0 /tmp/novafabric)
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
# and in syslog, and the job runs without one. (No `set -e`, for the same reason.)

TAG=prolog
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

NOVAFABRIC_HUB_ADDRESS="${NOVAFABRIC_HUB_ADDRESS:-localhost:7422}"
NOVAFABRIC_CLUSTER_ID="${NOVAFABRIC_CLUSTER_ID:-local}"
NOVAFABRIC_ENV="${NOVAFABRIC_ENV:-hpc}"

JOB_UID="${SLURM_JOB_UID}"
SPOOL_DIR="${BASE}/${SLURM_JOB_ID}"

no_spool() {
    say "no spool at ${SPOOL_DIR}: $1; job ${SLURM_JOB_ID} runs without a NovaFabric spool"
    exit 0
}

is_number "${SLURM_JOB_ID}" || no_spool "SLURM_JOB_ID is not a number"
is_number "${JOB_UID}" || no_spool "SLURM_JOB_UID is not a number"

# Create directory $1 with mode $2, and what is missing above it, or say why not in WHY. Each
# step is made from inside a directory that passed the check of `enter`. `mkdir -p` would
# follow a user's link, and take over a directory a user has just put there.
make_dir() {
    case "$1" in
        /*) ;;
        *) WHY="it is not an absolute path"; return 1 ;;
    esac
    up="${1%/*}"
    [ -d "${up:-/}" ] || make_dir "${up}" 0755 || return 1
    up="${1%/*}"  # the call above has changed it
    enter "${up:-/}" || return 1
    mkdir -m "$2" "./${1##*/}" 2>/dev/null || [ -d "$1" ] || { WHY="$1 cannot be created"; return 1; }
}

# True when root's /tmp/novafabric, the default base up to v0.122.0, is still there and is no
# longer the base. Anything else of that name may be a user's. A subshell: it changes nothing.
old_base() (
    [ "${BASE}" != /tmp/novafabric ] && cd /tmp 2>/dev/null || exit 1
    look ./novafabric
    [ "${FOUND} ${OWNER}" = "directory ${SELF}" ]
)

if [ ! -d "${BASE}" ]; then
    # Users pass through the base to their own directory; they cannot list it.
    make_dir "${BASE}" 0711 || no_spool "${BASE} is not used: ${WHY}"
    if old_base; then  # said once, when the new base is made
        say "spools are now in ${BASE}; those of earlier jobs stay in /tmp/novafabric, and" \
            "no epilog drains them (deploy/hpc/README.md, \"Moving an existing install out of /tmp\")"
    fi
fi
enter "${BASE}" || no_spool "${BASE} is not used: ${WHY}"
if [ -n "${CLOSED}" ] && [ "${JOB_UID}" != "${SELF}" ]; then
    say "${CLOSED} is closed to other users (chmod o+x opens it); unless a group or an ACL" \
        "lets user ${JOB_UID} through, job ${SLURM_JOB_ID} cannot write to its spool"
fi
umask 077

# Slurm drains a node whose SlurmdSpoolDir is full, and NovaFabric never deletes a spool. Said
# once: the file marks it. For a name with %h or %n the directory above it is checked.
MARK=./.shares-disk-with-slurmd
if [ ! -e "${MARK}" ]; then
    SLURMD_DIR=$(sed -n 's/^[[:space:]]*SlurmdSpoolDir[[:space:]]*=[[:space:]]*\([^[:space:]#]*\).*/\1/Ip' \
        "${SLURM_CONF:-/etc/slurm/slurm.conf}" 2>/dev/null | tail -n 1)
    SLURMD_DIR="${SLURMD_DIR:-/var/spool/slurmd}"
    case "${SLURMD_DIR}" in
        *%*) SLURMD_DIR="${SLURMD_DIR%%\%*}"; SLURMD_DIR="${SLURMD_DIR%/*}/" ;;
    esac
    if [ "$(stat -c %d . 2>/dev/null)" = "$(stat -c %d "${SLURMD_DIR}" 2>/dev/null)" ]; then
        say "${BASE} is on the same disk as Slurm's SlurmdSpoolDir, ${SLURMD_DIR}: Slurm drains the" \
            "node when that is full, and spools are never deleted. Use a separate file system or a" \
            "quota (deploy/hpc/README.md, \"Keep spools off Slurm's disk\")"
        (: > "${MARK}") 2>/dev/null
    fi
fi

# From here on every path is relative to the base, in which only root can change an entry.
JOB="./${SLURM_JOB_ID}"

# True when the job's directory is there and belongs to the job's user: the job was
# requeued, or the base is shared and another of its nodes made the directory.
ours() {
    look "${JOB}"
    [ "${FOUND} ${OWNER}" = "directory ${JOB_UID}" ]
}

if ! ours; then
    # What an earlier prolog made for root, or what another job with this id left, may hold
    # unsent events: it is moved aside. An empty one of root's is a directory that another
    # node's prolog is just giving to the user. (`ours` again, because it may have by now.)
    case "${FOUND}" in
        nothing) ;;
        directory|file)
            if [ "${FOUND} ${OWNER}" = "directory ${SELF}" ] && [ -z "$(ls -A "${JOB}")" ]; then
                chmod 0700 "${JOB}"
            elif ! ours; then
                KEPT="${JOB}.kept.$(date +%s).$$"
                ${LIMIT} mv "${JOB}" "${KEPT}" || no_spool "cannot move aside what is there"
                say "${SPOOL_DIR} was not this job's; kept as ${BASE}/${KEPT#./}"
            fi ;;
        *) no_spool "${FOUND}" ;;
    esac
    # The + says that it is a number: a user can have a number for a name.
    mkdir -m 0700 "${JOB}" 2>/dev/null
    ${LIMIT} chown -h "+${JOB_UID}" "${JOB}" 2>/dev/null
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
