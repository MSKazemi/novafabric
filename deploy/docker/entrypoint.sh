#!/bin/sh
set -e

# Ensure bind-mount directories exist (first boot on a fresh host path)
mkdir -p /data/capsules /data/nova /data/kuzu
# TMPDIR in the Compose stacks (a RAM tmpfs is too small for an evidence bundle).
mkdir -p /data/nova/tmp

PGHOST="${PGHOST:-postgres}"
PGPORT="${PGPORT:-5432}"
PGUSER="${PGUSER:-nova}"

# NOVA_MODE selects what this container runs:
#   dashboard — `nova serve`, the experimental dashboard. NOT read-only: it
#               exposes irreversible operations (ADR-0230).
#                         (HTTP + token file; front with TLS). Unchanged.
#   server              — `nova server start`, the multi-user REST API with
#                         OIDC/RBAC over Postgres. Auth is ON by default; set
#                         OIDC via NOVAFABRIC_SERVER_* env, else a local bearer
#                         token is generated. Never runs --insecure-no-auth.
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
