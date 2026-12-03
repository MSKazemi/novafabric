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
| `README.md` | This file |

Requirements: Docker Engine with the Compose v2 plugin (`docker compose`),
Python 3 (only to generate the password below), outbound access to the image
registries for the first pull.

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

# 3. Check the configuration without starting anything.
docker compose config --quiet

# 4. Pull the pinned images and start.
docker compose pull
docker compose up -d
docker compose ps        # both services should reach "healthy"
```

If you set `NOVA_DATA_DIR`, put it in `.env` too, so every later
`docker compose` command uses the same directory.

`docker compose config` (without `--quiet`) prints resolved values, including
the password: treat its output as secret.

## 3. Open the dashboard

The dashboard listens on `127.0.0.1:4321` only. Its access URL, including a
session token, is in the container log:

```bash
docker compose logs nova
```

Treat that log as secret. From another machine, tunnel the port
(`ssh -L 4321:localhost:4321 <user>@<host>`) instead of publishing it on a
public interface.

## 4. Upgrade

1. Back up first, and copy the data directory too. The single quotes make
   the container's shell expand `POSTGRES_USER` and `POSTGRES_DB`, which
   `compose.yaml` sets for the `postgres` service:

   ```bash
   docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" --format=custom "$POSTGRES_DB"' > pre-upgrade.dump
   ```
2. Unpack the new bundle into its own directory and verify it (step 1).
3. Copy `.env` from the old bundle directory into the new one (keep mode 0600).
4. In the old directory: `docker compose down` (never `down -v`, which deletes the volumes).
5. In the new directory: `docker compose pull && docker compose up -d`.

The project name is fixed (`name: novafabric`), so the new bundle reuses the
same volumes from any directory. The `nova` container runs the database
migrations to its own version when it starts.

## 5. Roll back

Stop the new bundle (`docker compose down`) and start the previous one from
its own directory (`docker compose up -d`). The previous image also runs
migrations at start, against a schema the newer release may already have
migrated; that path is not tested for this bundle. If the `nova` service
does not become healthy, restore the backup from step 4.1 into a fresh
PostgreSQL volume.

## 6. Stop and remove

```bash
docker compose down        # stops the stack, keeps the data volumes
```

Your capsules and the dashboard registry stay in the data directory.
