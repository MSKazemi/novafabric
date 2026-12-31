# NovaFabric @VERSION@ — single-host Docker Compose bundle

**Status: experimental.** This bundle runs PostgreSQL and the experimental
NovaFabric dashboard (`nova serve`) on one host from published images. It is
not a hardened production installer: TLS, identity, backups and host
security stay with the operator. You do not need the NovaFabric source tree
or a local image build.

Images, each pinned by tag **and** digest (Docker pulls the digest; the tag is
for people):

@IMAGES@

| File | What it is |
|---|---|
| `compose.yaml` | The stack: `postgres` and `nova` (dashboard on `127.0.0.1:4321`) |
| `env.example` | The variables the stack reads; no credentials |
| `bundle.json` | Machine-readable version and image references |
| `SHA256SUMS` | SHA-256 of every other file, `sha256sum -c` format |
| `compose_preflight.py` | Read-only host and configuration check, run before `docker compose up` (experimental) |
| `README.md` | This file |

Requirements: Docker Engine with the Compose v2 plugin (`docker compose`),
Python 3 (to generate the password and run the preflight below; standard
library only), outbound access to the image registries for the first pull.

## 1. Verify the bundle

```bash
sha256sum -c SHA256SUMS
```

Every line must say `OK`. `SHA256SUMS` travels inside the bundle, so it shows
the files are intact, not who made them: compare the bundle's own checksum
with the one published next to it on the release page when one is published.

Optionally check the NovaFabric image signature (cosign 3.x; the image is
signed keyless by the release workflow, `release-image.yml` for releases after
v0.109.0):

```bash
cosign verify "ghcr.io/mskazemi/novafabric:@VERSION@" \
  --certificate-identity "https://github.com/MSKazemi/novafabric/.github/workflows/release-image.yml@refs/tags/v@VERSION@" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

For v0.109.0 and earlier the signer is `publish-image.yml` in place of
`release-image.yml` in that identity.

The `docker-manifest-digest` cosign prints must equal the digest in
`compose.yaml`.

## 2. Install

Run these in the unpacked bundle directory.

```bash
# 1. Create .env with a random PostgreSQL password (mode 0600, never printed).
#    `set -C` makes the redirect fail instead of overwriting an existing .env.
(umask 077; set -C; python3 -c 'import secrets; print("NOVA_POSTGRES_PASSWORD=" + secrets.token_hex(32))' > .env)

# 2. Create the data directories, owned by the container user (uid 1000).
DATA="${NOVA_DATA_DIR:-$HOME/novafabric-data}"
mkdir -p "$DATA/capsules" "$DATA/nova"
sudo chown -R 1000:1000 "$DATA"   # skip if you are uid 1000 already
# Keep the choice in .env, so a later run from another shell or with sudo, where
# HOME may differ, does not start on a new, empty directory.
grep -q '^NOVA_DATA_DIR=' .env || printf 'NOVA_DATA_DIR=%s\n' "$DATA" >> .env

# 3. Check the host and the configuration without starting anything.
python3 compose_preflight.py --compose-file compose.yaml
docker compose config --quiet

# 4. Pull the pinned images and start.
docker compose pull
docker compose up -d
docker compose ps        # both services should reach "healthy"
```

If you set `NOVA_DATA_DIR`, put it in `.env` too, so every later
`docker compose` command uses the same directory.

### The preflight (experimental)

`compose_preflight.py` prints one `PASS` / `WARN` / `FAIL` / `SKIP` line per
check, each problem with a one-line `fix:`, and exits 1 only when a check
FAILs (`--json` for machine-readable output). It checks Docker and the Compose
plugin, the host architecture, that `.env` is a regular file only you can
read, that `NOVA_POSTGRES_PASSWORD` is set and not a demonstration value, that
the published port is free, that each image is pinned by digest, that the
`nova` service's authentication and TLS settings are coherent with where its
port is published (plain HTTP beyond loopback warns), that the data
directories exist and uid 1000 can write them, and the free disk space. With
`--backup-dir <dir>` it also reports whether that directory holds a backup and
how old the newest one is (a warning past `--max-backup-age-days`, default 7).

It is read-only: it writes, creates and deletes nothing, starts or pulls
nothing, contacts no registry, and never prints a secret value. The only
commands it runs are `docker info` and `docker compose version`.

Some thresholds are heuristics, not measured requirements:

| Check | WARN | FAIL |
|---|---|---|
| Free disk under the data directory and Docker's root directory | under 5 GiB (change with `--min-free-gib`) | under 1 GiB |
| Length of a secret such as `NOVA_POSTGRES_PASSWORD` | under 16 characters | empty, unset, a placeholder or a known demonstration value |

Run it before the stack is up: once it runs, the dashboard port is in use and
the port check reports FAIL.

`docker compose config` (without `--quiet`) prints resolved values, including
the password: treat its output as secret.

## 3. Open the dashboard

The dashboard listens on `127.0.0.1:4321` only and needs a session token.
The `nova` container keeps it in `/data/nova/.serve-token` (mode 0600, under
the `nova/` data directory) and reuses it across restarts. The container log
shows only its fingerprint, not the token. Print it with:

```bash
docker compose exec -T nova cat /data/nova/.serve-token
```

Then open `http://127.0.0.1:4321/dashboard` and paste it into the connect form
(not into the address bar), or send it as
`Authorization: Bearer <token>` from scripts. Treat the token as a password:
it carries the `admin` scope, which can delete runs. From another machine,
tunnel the port (`ssh -L 4321:localhost:4321 <user>@<host>`) instead of
publishing it on a public interface.

### Hardening

`compose.yaml` keeps PostgreSQL on an internal network with no route out and no
published port, and runs both services on a read-only root filesystem with every
Linux capability dropped and `no-new-privileges` (PostgreSQL adds back the five
capabilities its entrypoint needs). Keep these settings when you adapt the file.
For TLS, put a reverse proxy on this host in front of `127.0.0.1:4321`; see
"Reach the dashboard over TLS" in the NovaFabric installation guide.

## 4. Upgrade

1. Back up first, and copy the data directory too. The single quotes make
   the container's shell expand `POSTGRES_USER` and `POSTGRES_DB`, which
   `compose.yaml` sets for the `postgres` service:

   ```bash
   (umask 077; docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" --format=custom "$POSTGRES_DB"' > pre-upgrade.dump)
   ```
2. Unpack the new bundle into its own directory and verify it (step 1).
3. Copy `.env` from the old bundle directory into the new one (keep mode 0600)
   and run the preflight there (step 2.3; expect the port check to FAIL while
   the old stack still runs).
4. In the old directory: `docker compose down` (never `down -v`, which deletes the volumes).
5. In the new directory: `docker compose pull && docker compose up -d`.

The project name is fixed (`name: novafabric`), so the new bundle reuses the
same volumes from any directory. The `nova` container runs the database
migrations to its own version when it starts.

## 5. Roll back

Stop the new bundle and start the previous one from its own directory:

```bash
docker compose down         # in the new bundle's directory
docker compose up -d --wait # in the previous bundle's directory
```

The previous image runs its migrations at start, against a schema the newer
release may already have migrated. It does not start when the newer release added
a migration on either track (`Can't locate revision` in `docker compose logs nova`);
0.122.0 does not start after a later release. If `nova` does not become healthy, restore
the backup from step 1 of the upgrade into a fresh PostgreSQL volume. Run these
in the previous bundle's directory, where `pre-upgrade.dump` is:

```bash
(umask 077; docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" --format=custom "$POSTGRES_DB"' > post-upgrade.dump)
docker compose down
docker volume rm novafabric_pg-data
docker compose up -d --wait postgres
docker compose exec -T postgres sh -c 'until pg_isready -q -h 127.0.0.1 -U "$POSTGRES_USER"; do sleep 1; done'
docker compose exec -T postgres psql --username=nova --dbname=nova --set=ON_ERROR_STOP=1 --command='CREATE ROLE novafabric_app NOLOGIN NOBYPASSRLS' --command='CREATE ROLE novafabric_migrator NOLOGIN BYPASSRLS'
docker compose exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --single-transaction --exit-on-error' < pre-upgrade.dump
docker compose up -d --wait
```

- The first line keeps the current database in `post-upgrade.dump` before its
  volume is deleted, so you can go forward again.
- The `pg_isready` line waits for the server to accept TCP connections. On a
  fresh volume PostgreSQL first runs a temporary, socket-only server to set
  itself up, and the healthcheck of a bundle before 0.111.0 can pass on it.
- The `CREATE ROLE` line re-creates the two roles the migrations made. Roles
  live outside the database, so `pg_dump` does not hold them, and the dump's
  grants and row-level security policies name them.
- The restore runs in one transaction and stops at the first error.

This restores PostgreSQL only: what it recorded after the backup is gone from
the running stack (it is in `post-upgrade.dump`). The data directory and the
`kuzu-data` volume keep what the newer release wrote, capsules included;
restore your copy of the data directory from step 1 if you need its older
state.

Rolling back from 0.110.0 or later to 0.109.0 or earlier needs this restore,
or the stamp move below: 0.110.0 keeps the MetadataStore migration stamp in a
table of its own (`alembic_version_metadata`), which earlier releases do not
read, so they replay their migrations onto the existing schema and fail. The
upgrade guide's section on the MetadataStore version table describes moving
the stamp back instead, which keeps what was recorded after the backup; that
is not tested for this bundle.

Tested: an upgrade from 0.109.0 to 0.110.0 and back, with this restore, keeps
the dashboard token, a sealed capsule and a PostgreSQL row, and 0.109.0 then
captures again. Both bundles were built from this release's template
(`scripts/compose_bundle_smoke.py --upgrade-from` in the NovaFabric
repository). An upgrade from the published 0.110.0 bundle to a later build and
back rolled back without the restore. From the first release after 0.110.0, the release workflow runs
the same check from the previous release's signed bundle before it signs this
one. The check runs the restore above every time, also when the previous
release starts without it.

## 6. Stop and remove

```bash
docker compose down        # stops the stack, keeps the data volumes
```

Your capsules and the dashboard registry stay in the data directory.
