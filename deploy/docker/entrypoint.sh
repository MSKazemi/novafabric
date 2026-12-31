#!/bin/sh
set -e

# Ensure bind-mount directories exist (first boot on a fresh host path)
mkdir -p /data/capsules /data/nova /data/kuzu
# TMPDIR in the Compose stacks (a RAM tmpfs is too small for an evidence bundle).
mkdir -p /data/nova/tmp

# Older images left the NovaFabric home, the audit log and the keyring at their defaults
# under /home/nova. A container that still has them there (a mounted home) is told which
# one is used now: a second audit log, or new keys and an empty store beside the old ones,
# must not start unnoticed. Nothing is moved or deleted, and nothing here stops the start.
tell_older() {  # <what> <variable> <path in use, may be empty> <older path>
    # Empty: the variable is unset, so the default (the older path) is the one in use.
    if [ -z "$3" ] || [ ! -e "$4" ] || [ "$3" -ef "$4" ] || [ "${3%/}" = "${4%/}" ]; then
        return 0
    fi
    echo "[nova] notice: the $1 in use is $3 ($2)."
    echo "[nova] notice: an older $1 is at $4. It is not read, moved or deleted."
    echo "[nova] notice: to keep using the older one, start the container with -e $2=$4 (docs/ops/upgrade-guide.md)."
}
tell_older "NovaFabric home" NOVAFABRIC_HOME "${NOVAFABRIC_HOME:-}" "${HOME:-/home/nova}/.novafabric"
older_data="${HOME:-/home/nova}/.local/share"
case "${XDG_DATA_HOME:-}" in /*) older_data="$XDG_DATA_HOME" ;; esac
older_audit="$older_data/novafabric/audit.jsonl"
tell_older "audit log" NOVAFABRIC_AUDIT_LOG_PATH "${NOVAFABRIC_AUDIT_LOG_PATH:-}" "$older_audit"
# The image does not create this directory: someone mounted it to keep the audit log.
if [ -n "${NOVAFABRIC_AUDIT_LOG_PATH:-}" ] && [ -d "${older_audit%/*}" ] && [ ! -e "$older_audit" ] \
    && ! [ "${NOVAFABRIC_AUDIT_LOG_PATH%/*}" -ef "${older_audit%/*}" ]; then
    echo "[nova] notice: the audit log in use is $NOVAFABRIC_AUDIT_LOG_PATH (NOVAFABRIC_AUDIT_LOG_PATH). ${older_audit%/*} exists, but the audit log is not written there."
fi
tell_older "trust keyring" NOVAFABRIC_KEYRING_DIR "${NOVAFABRIC_KEYRING_DIR:-}" \
    "${HOME:-/home/nova}/.config/novafabric/keyring"
tell_older "saved views directory" NOVAFABRIC_VIEWS_DIR "${NOVAFABRIC_VIEWS_DIR:-}" "$PWD/.novafabric/views"

PGHOST="${PGHOST:-postgres}"
PGPORT="${PGPORT:-5432}"
PGUSER="${PGUSER:-nova}"

# NOVA_MODE selects what this container runs:
#   dashboard — `nova serve`, the experimental dashboard. NOT read-only: it
#               exposes irreversible operations (ADR-0230).
#                         (HTTP + token file; front with TLS). Unchanged.
#   server              — `nova server start`, the multi-user REST API with
#                         OIDC/RBAC over Postgres. Auth is ON by default; OIDC
#                         is set in the oidc: block of a mounted server.yaml (no
#                         env vars), else a local bearer token is generated.
#                         Never runs --insecure-no-auth.
NOVA_MODE="${NOVA_MODE:-dashboard}"

# Any other value is refused before anything runs. It used to fall through to
# dashboard mode, so a typo such as NOVA_MODE=Server or NOVA_MODE=sever started
# the experimental dashboard (`--insecure`, irreversible operations) in place of
# the authenticated API server the operator asked for.
case "$NOVA_MODE" in
    dashboard|server) ;;
    *)
        echo "[nova] error: unknown NOVA_MODE '$NOVA_MODE'; set it to 'dashboard' or 'server' (unset means dashboard)" >&2
        exit 2
        ;;
esac

# Migrate to the packaged script head by default. The server refuses to start
# when the schema is stamped behind head (SchemaSkewError), so a pinned-below
# revision breaks the deploy; operators who must pin can override NOVA_DB_REVISION.
NOVA_DB_REVISION="${NOVA_DB_REVISION:-head}"

echo "[nova] waiting for postgres at ${PGHOST}:${PGPORT}..."
until pg_isready -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -q; do
    sleep 1
done
echo "[nova] postgres ready."

if [ "$NOVA_MODE" = "server" ]; then
    # Server mode migrates BOTH tracks. Each keeps its own version table (the
    # registry track `alembic_version`, which `nova server start`'s schema-skew
    # guard checks against NOVAFABRIC_POSTGRES_DSN; the MetadataStore track
    # `alembic_version_metadata`), so in the bundled compose stack, where both
    # DSNs name the same database, neither overwrites the other's stamp.
    # The MetadataStore track runs first: on a database an earlier image stamped
    # with a MetadataStore revision in `alembic_version`, it moves that stamp to
    # its own table once (refusing an ambiguous state), which the registry track
    # needs before it can run. NOVA_DB_REVISION pins the registry track (the one
    # the guard checks); the MetadataStore track goes to its head.
    echo "[nova] running schema migrations (MetadataStore track: nova db upgrade --backend postgres --revision head)..."
    nova db upgrade --backend postgres --revision head
    echo "[nova] running schema migrations (registry track: nova db upgrade --track registry --backend postgres --revision ${NOVA_DB_REVISION})..."
    nova db upgrade --track registry --backend postgres --revision "$NOVA_DB_REVISION"
    NOVA_PORT="${NOVA_PORT:-7433}"
    echo "[nova] starting multi-user REST API server (OIDC/RBAC/Postgres) on 0.0.0.0:${NOVA_PORT} [workers=${NOVA_WORKERS:-1}] ..."
    exec nova server start \
        --backend postgres \
        --host 0.0.0.0 \
        --port "${NOVA_PORT}" \
        --workers "${NOVA_WORKERS:-1}"
fi

# Dashboard mode (`nova serve`, SQLite registry) keeps the MetadataStore track.
echo "[nova] running schema migrations (nova db upgrade --backend postgres --revision ${NOVA_DB_REVISION})..."
nova db upgrade --backend postgres --revision "$NOVA_DB_REVISION"

# Up to v0.122.0 a capture run in the container went to the store under the home. The
# dashboard reads one store only, so runs recorded there would be missing without a word.
for older_capsule in /data/nova/capsules/*/capsule.yaml; do
    if [ -e "$older_capsule" ] && ! [ /data/nova/capsules -ef /data/capsules ]; then
        echo "[nova] notice: the dashboard reads /data/capsules. It does not list the capsules that are in /data/nova/capsules (docs/ops/upgrade-guide.md)."
        break
    fi
done

# Commands the dashboard starts inherit this; the flag below reaches only `nova serve`
# itself. Not set in server mode, whose store is under NOVAFABRIC_HOME. `docker exec`
# does not see an export: pass the variable there.
export NOVAFABRIC_CAPSULE_DIR="${NOVAFABRIC_CAPSULE_DIR:-/data/capsules}"

echo "[nova] starting dashboard on 0.0.0.0:${NOVA_PORT:-4321} ..."
exec nova serve --experimental \
    --host 0.0.0.0 \
    --insecure \
    --no-browser \
    --topology \
    --tv5 \
    --capsule-dir /data/capsules \
    --db-path /data/nova/registry.db \
    --port "${NOVA_PORT:-4321}"
