# Single-host Ansible role: NovaFabric server under systemd

**Status: experimental.** The role installs and runs `nova server start` (server mode,
itself experimental) on one Linux host. CI runs `ansible-lint` (production profile) and
`ansible-playbook --syntax-check` on every change under `deploy/ansible/`. A manual
CI job ([`ansible-idempotence.yml`](../../docs/ops/ansible-idempotence.md)) installs it
twice in a systemd container and checks that the second run changes nothing; it has passed on
test VMs and on GitHub Actions, but is manual-only, and there is no Molecule job. Read the tasks before you run them; they are short on purpose.

This is separate from [`deploy/hpc/ansible/`](../hpc/ansible/install.yml), which
deploys Slurm prolog/epilog scripts and is unchanged.

## What it does

| Step | How |
|---|---|
| Service account | System user and group `novafabric`, shell `/usr/sbin/nologin`, home = the data dir |
| Package | `novafabric[server]==<novafabric_version>` from PyPI (or your mirror) into `/opt/novafabric/venv`, owned by root. There is no default version: you pin it |
| Config | `/etc/novafabric/server.yaml` (0640 root:novafabric, no secrets), `novafabric.env` (0644, paths), `secrets.env` (0600 root:root, DSN and tokens from your vault) |
| Upgrade | When `novafabric_version` differs from the installed release: a backup set with the installed release (`novafabric_backup_before_upgrade`, on by default), then the service is stopped, then pip replaces the release. With no readable installed release but data an earlier one migrated (after `uninstall.yml`, or a failed pip run), the set is taken with the new release, before the migrations |
| Migrations | On every run, before the server is (re)started: `nova db upgrade --backend <backend>` (MetadataStore), then `nova db upgrade --track registry --backend <backend>` (the registry the server opens). At head they change nothing |
| Secrets | Only in `secrets.env`. The service, the backup unit and every `nova` command that needs a secret (migrations, restore, the pre-upgrade backup) read it through systemd: those commands run as transient units (`systemd-run --wait --pipe`) as the service user, under the service's sandbox. No secret is in an Ansible task's arguments or environment |
| Service | `novafabric.service`: `NoNewPrivileges`, `ProtectSystem=strict`, `ReadWritePaths=` the data dir only, `ProtectHome`, `PrivateTmp`, `PrivateDevices`, an empty capability set, `@system-service` syscall filter, `Restart=on-failure` |
| Health | Waits for `GET /readyz` to answer 200 (database reachable, schema at head). A full or read-only volume still answers 200, with `"status": "degraded"` |
| TLS reverse proxy (opt-in, experimental) | nginx on the same host, terminating TLS with your certificate in front of the loopback server ([below](#tls-reverse-proxy-opt-in)) |
| Backups (opt-in) | `novafabric-backup.timer` runs `nova backup create --home … -o <backup dir>/` daily |
| Restore | `restore.yml`: refuses existing data without force → `nova backup verify` → stop → `nova restore` → both migrations → start → `/readyz` |
| Uninstall | `uninstall.yml`: removes the units, the virtualenv and the role's nginx site. Data, backups and the user are always kept |

What the role leaves to you: Postgres (it only takes a DSN), TLS certificates and their
renewal, firewalling, and where backup sets go after they are written.

## Layout on the host

| Path | Contents | Writable by the service |
|---|---|---|
| `/var/lib/novafabric/` (`novafabric_data_dir`) | `HOME` of the service | yes, the only path |
| `/var/lib/novafabric/home/` (`novafabric_home`) | `NOVAFABRIC_HOME`: registry, capsules, keys, seal state, `.server-token`; with SQLite also the MetadataStore (`metadata.db`) | yes |
| `/var/lib/novafabric/audit/audit.jsonl` | the hash-chained audit log (`NOVAFABRIC_AUDIT_LOG_PATH`; `NOVAFABRIC_HOME` does not move it) | yes |
| `/opt/novafabric/venv/` | the pinned package | no |
| `/etc/novafabric/` | config and secrets | no |
| `/var/backups/novafabric/` | backup sets: pre-upgrade sets, and the timer's when it is on | only the backup units |

## Requirements

- Controller: `ansible-core` 2.16 or newer. The role uses `ansible.builtin` modules only,
  no collections. Ansible is not a NovaFabric dependency: you install and run it on your
  controller. ansible-core and ansible-lint are GPL-3.0 and are used only as external
  command-line tools (by you, and in CI); NovaFabric never imports or ships them. The role
  is YAML and Jinja under Apache-2.0 and ships no Python plugins, and a test keeps it so.
- Target: systemd (the role runs `systemd-run --wait --pipe`) and Python 3.12 or newer
  (the role checks this). The default OS package
  list (`python3`, `python3-venv`, `python3-packaging`, `acl`) uses Debian/Ubuntu names. The
  role is written for Ubuntu 24.04 and Debian 13; the idempotence script checked both in containers on 2026-12-18, which is not a support promise. On other
  distributions, override `novafabric_os_packages` and `novafabric_python`.
- Postgres backend: a database you run, and `pg_dump`/`pg_restore` on the host (backups,
  including the pre-upgrade one, use `--profile pg` by default). The role installs no Postgres and has
  no default password or DSN. The registry and the MetadataStore share that database
  (`NOVAFABRIC_METADATA_BACKEND=postgres`, with the same DSN), as in the Helm chart and the
  Docker image. The first MetadataStore migration creates the `novafabric_app` and
  `novafabric_migrator` roles, so the DSN's user needs `CREATEROLE` and `BYPASSRLS` (or
  superuser), or an administrator creates both roles first; see section 4c of the
  [upgrade guide](../../docs/ops/upgrade-guide.md#4c-metadatastore-tables-in-server-mode).

## Quick start

```bash
cd deploy/ansible
cp inventory.example.yml inventory.yml        # set the host and novafabric_version
mkdir -p group_vars/novafabric_servers
ansible-vault create group_vars/novafabric_servers/vault.yml
ansible-playbook -i inventory.yml site.yml --ask-vault-pass
```

The vault file holds the secrets. Do not commit `inventory.yml` or `group_vars/` back into a
clone of this repository. The role has no default for any of the secrets:

```yaml
# group_vars/novafabric_servers/vault.yml (encrypted)
novafabric_postgres_dsn: "postgresql://nova:…@db.internal:5432/novafabric"  # postgres backend only
novafabric_server_token: "…at least 32 random characters…"                  # optional
novafabric_scim_token: "…"                                                   # optional, SCIM only
```

Without `novafabric_server_token` the server generates a local bearer token on first
start and keeps it at `/var/lib/novafabric/home/.server-token` (mode 0600). Under
systemd only its fingerprint is logged; read the file to get the token.

Run the playbook again whenever you like. Every task is written to converge: with
unchanged inputs a re-run should report no changes and not restart the service (the manual
idempotence job checks this in a container; it is not run on pull requests). The migrations run on every run; at head they change
nothing and report `ok`. `nova db upgrade` prints the same lines whether or not it
applied a revision, so the role decides "changed" from a record of the release and
backend the last completed migration ran for (`/var/lib/novafabric/.ansible-migrated`).

### Upgrade

Change `novafabric_version` and re-run `site.yml`. The role:

1. takes a backup set with the **installed** release, while it still serves
   (`novafabric_backup_before_upgrade: true`, the default; same command, profile and
   directory as the timer). A failed backup stops the play before anything changes;
2. stops the service, so the virtualenv is never replaced under a running server;
3. installs the new release;
4. migrates both tracks (below), and only then starts the service and waits for
   `/readyz`.

If the migration fails, the play stops and the service stays stopped. Fix the cause and
re-run: the migration runs again on every run, so the new release never starts on the
old schema. See also the [upgrade guide](../../docs/ops/upgrade-guide.md).

If there is no installed release to back up with (you ran `uninstall.yml`, which keeps the
data, or a pip run failed), the role reads which release last migrated the data
(`.ansible-migrated`). If it differs from `novafabric_version`, the role installs the new
release and takes the backup set with it, before any migration. A failed backup stops the
play with the schema unchanged; re-running tries again. The same happens when a migration
failed and you run `site.yml` again: that later set may hold a partly migrated database, so
roll back to the first set taken for the upgrade.

### Rollback

There is no in-place downgrade. Installing an older `novafabric_version` alone does not
work when the newer one added a migration on either track: the older `nova db upgrade`
stops (`Can't locate revision`) or its server refuses to start (`E-SKEW-AHEAD`), and no
schema downgrade is supported. To roll back:

1. on the host, stop the service and put the older release into the virtualenv:
   `sudo systemctl stop novafabric`, then
   `sudo /opt/novafabric/venv/bin/python -m pip install "novafabric==<older>"`;
2. run `restore.yml` with the pre-upgrade set (`novafabric_restore_force=true`); it is
   the first `nova-backup-*` set taken for that upgrade, in `/var/backups/novafabric/`;
3. set `novafabric_version` back to the older release and run `site.yml`.

The order matters: `restore.yml` migrates the restored data to the release that is
installed, so with the newer one still there the older one cannot use the result. Any data
written after the upgrade is lost. The restore and the older release's migrations and start
were tested without Ansible; these three steps were not run as a playbook.

### Why two migrations, MetadataStore first

NovaFabric has two Alembic tracks. `nova db upgrade --backend <backend>` migrates the
MetadataStore; `nova db upgrade --track registry --backend <backend>` migrates the
registry, the database `nova server start` opens and whose schema-skew guard refuses to
start on a schema behind the installed release. Each track keeps its stamp in its own
version table (`alembic_version_metadata` and `alembic_version`), so on Postgres both can
migrate one database. The role runs them in the same order as the Docker image and the
Helm chart: MetadataStore first, then registry.

**One-time stamp move.** If you point the role at a Postgres database that an earlier
chart or Docker image migrated, its MetadataStore stamp may still sit in
`alembic_version`. The first MetadataStore run moves it to `alembic_version_metadata`
once and logs `moved the MetadataStore stamp … (one-time)`; the registry track then runs.
If both tables hold a MetadataStore stamp, the migration refuses and changes nothing,
and the play stops before the restart (with Postgres the old process keeps serving). Section 4b of the
[upgrade guide](../../docs/ops/upgrade-guide.md#4b-the-metadatastore-version-table-and-the-one-time-stamp-move)
shows how to inspect and fix that state. On a fresh host there is nothing to move.

## Variables

All inputs, with defaults, are in [`roles/novafabric/defaults/main.yml`](roles/novafabric/defaults/main.yml).
The ones you are most likely to set:

| Variable | Default | Notes |
|---|---|---|
| `novafabric_version` | none (required) | exact release, for example `"0.125.0"` |
| `novafabric_backend` | `sqlite` | `postgres` needs `novafabric_postgres_dsn` |
| `novafabric_host` / `novafabric_port` | `127.0.0.1` / `7433` | a port below 1024 adds `CAP_NET_BIND_SERVICE` and nothing else |
| `novafabric_workers` | `1` | more than 1 needs Postgres |
| `novafabric_oidc_issuer_url` / `novafabric_oidc_audience` | empty | OIDC is on when both are set |
| `novafabric_tls_cert_path` / `novafabric_tls_key_path` | empty | native TLS; the key must be owned by `novafabric` at 0600 |
| `novafabric_rate_limits_enabled` | `false` | the server guide recommends `true` for any non-loopback bind |
| `novafabric_server_config_extra` | `{}` | more top-level `server.yaml` keys; secret keys are refused |
| `novafabric_proxy_enabled` | `false` | [TLS reverse proxy](#tls-reverse-proxy-opt-in); needs a server name and certificate and key paths |
| `novafabric_pip_find_links` | empty | a local wheel directory on the target; installs with `--no-index` |
| `novafabric_pip_index_url` | empty | an internal package mirror |
| `novafabric_backup_before_upgrade` | `true` | a backup set with the installed release before a different `novafabric_version` replaces it |
| `novafabric_backup_timer_enabled` | `false` | daily `nova backup create` |
| `novafabric_backup_profile` | `local`; `pg` with the postgres backend | `pg` dumps the database and needs `pg_dump` on the host; used by the timer and the pre-upgrade backup |
| `novafabric_no_log` | `true` | hides the results of the secrets template and of the `nova` commands (their output) from Ansible output. Secrets never appear in a task's arguments or environment either way: they reach `nova` only through `secrets.env`, read by systemd |

### Misspelt variables

Ansible ignores a variable no role reads, so a misspelt `novafabric_rate_limits_enabled` would
leave the rate limits off without a word. `site.yml`, `restore.yml` and `uninstall.yml` therefore
stop first, before anything changes on the host, when a host has a variable that starts with
`novafabric_` and that the role does not have. The message gives every such name and the closest
input. Give your own helper variables, and those of your other roles in the same play, another prefix.

Not covered:

- a name without the exact prefix (`novafrabic_port`, `nova_port`, `NOVAFABRIC_PORT`);
- a value the role computes itself, in `roles/novafabric/vars/main.yml` (`novafabric_server_config`,
  `novafabric_unit_properties`): the role knows the name, and Ansible drops your inventory's value.
  Set the inputs in `defaults/main.yml`, such as `novafabric_server_config_extra`. There is no
  `novafabric_tls_enabled`: native TLS is on when both `novafabric_tls_*_path` are set.

The expressions are tested without Ansible; `ansible-idempotence.yml` runs the check in a real play
when it is started.

### Offline installs

Copy the wheels for `novafabric[server]==<version>` and its dependencies to a directory
on the target (see the [air-gapped install guide](../../docs/ops/air-gapped-install.md))
and set `novafabric_pip_find_links` to it. The role then installs with
`pip --no-index --find-links <dir>` and needs no network access.

## TLS reverse proxy (opt-in)

**Status: experimental.** Off by default; without it the server listens on loopback only.
On 2026-12-24 the rendered site passed [a check by hand](#checking-the-proxy-site) in one real
nginx (the official 1.30 container image) in front of one `nova server` on SQLite. The play
itself has not been run with the proxy on, nor with a distribution's nginx package: try it on
a test host first.

Put the certificate chain and key on the target, then:

```yaml
novafabric_proxy_enabled: true
novafabric_proxy_server_name: nova.example.org
novafabric_proxy_tls_cert_path: /etc/ssl/novafabric/fullchain.pem
novafabric_proxy_tls_key_path: /etc/ssl/novafabric/privkey.pem
novafabric_rate_limits_enabled: true    # recommended once the server is reachable
```

The key must be owned by root with mode 0600 (or 0400), or the play stops before it
touches nginx. The site offers TLS 1.2 and 1.3 only, with forward-secret AEAD suites. If
another nginx site is the default on the same port, its protocol settings can apply to the
handshake, so keep that port to this site or give it the same settings.
`Strict-Transport-Security` is off: set `novafabric_proxy_hsts_enabled: true` (one year,
this host name only) once clients trust your certificate. Browsers remember it, so turning
it off again does not undo it for them.

The role installs nginx (BSD-2-Clause) from the distribution's packages (your OS mirror on
a host without internet), writes `/etc/nginx/conf.d/novafabric-ansible.conf`, checks it
with `nginx -t` and reloads nginx. A site that fails the check is removed again and the
play fails. The proxy listens on `novafabric_proxy_listen_address`:`novafabric_proxy_port`
(`0.0.0.0:443` by default), forwards to `127.0.0.1:novafabric_port` with the client's
address in `X-Forwarded-For`, and sends a fixed `Host`.

Every client of the proxy reaches the server over loopback, so the server cannot tell that
it is exposed. The role therefore refuses to enable the proxy with `insecure_no_auth`,
`demo_device_grant`, `observability.metrics_exempt`, native TLS, or a `novafabric_host`
other than `127.0.0.1`. Those checks cover `server.yaml`; do not set the matching
`NOVAFABRIC_SERVER_*` variables on the unit by hand.

Plain HTTP on the proxy port is refused by nginx (`400`). An upload over the server's limit of
256 MiB gets the server's `413 payload_too_large`; past `novafabric_proxy_max_body_size` (257m)
nginx answers `413` itself, with an HTML page.

Requests are logged to `/var/log/nginx/access.log` with the path only: no query string, no
Referer and no `Authorization` header, because a client may put a token there by mistake. The
nginx **error** log cannot be limited this way: when a request fails in nginx, its line holds
the whole request line, query string included. Send tokens in the `Authorization` header only.

Not handled by the role:

- **Certificates.** It never requests or renews one. After replacing the files, run
  `systemctl reload nginx` on the host; the play sees no change.
- **The distribution's default nginx site** (port 80 on Debian and Ubuntu) and any other
  site are left as they are while the proxy is on.
- **Firewalling**, and an HTTP to HTTPS redirect.

Setting `novafabric_proxy_enabled: false` again, or running `uninstall.yml`, removes this
role's site. If the role installed nginx (it records that in
`/etc/nginx/novafabric-installed-nginx`), it also stops and disables it, so nothing is left
listening; delete that file first if you have since added your own sites. An nginx that was
there before the role is only reloaded. nginx stays installed either way.

### Checking the proxy site

`ci/proxy_check.py` (**experimental**, started by hand, Linux) renders the role's site with its
defaults, makes a throwaway certificate, and runs a pinned nginx container in front of a real
`nova server`. From the repository root, with Docker and `openssl`:

```bash
uv run python deploy/ansible/ci/proxy_check.py
```

It checks `nginx -t`, TLS versions, health, uploads at and above the limit, replay event
streams, redirects, that a client cannot choose its own address for rate limits, the audit
actor, plain HTTP, that the server port answers on loopback only, and that no token is in the
access log. It needs about 1.5 GB of free disk for a short time and removes what it started.
`NGINX_IMAGE` selects another image. It does not run the playbook.

## Backups

With `novafabric_backup_timer_enabled: true` the role installs a daily timer that runs
`nova backup create --home /var/lib/novafabric/home --profile local -o /var/backups/novafabric/`
(`--profile pg` with the postgres backend)
as the service user. SQLite stores are copied with the online-backup API, so the server
keeps running. The role does not prune old sets or copy them off the host: put
`novafabric_backup_dir` on another volume and ship the sets somewhere else yourself. A set
holds the PII key store (`dek.db`), so treat it as sensitive. Signing keys are left out
unless `novafabric_backup_include_keys: true`. See
[Backup and restore](../../docs/ops/backup-restore.md).

## Recovery

```bash
# a set already on the host
ansible-playbook -i inventory.yml restore.yml --limit nova01 \
  -e novafabric_restore_set=/var/backups/novafabric/nova-backup-<set_id>.tar.gz

# a set on the controller, copied to the host first
ansible-playbook -i inventory.yml restore.yml --limit nova01 \
  -e novafabric_restore_set_src=./nova-backup-<set_id>.tar.gz -e novafabric_restore_force=true
```

Before it stops anything the playbook runs `nova backup verify`, so a damaged set ends the
play with the service still running. Then it stops the service and runs
`nova restore <set> --home /var/lib/novafabric/home` (in a transient systemd unit that
reads `secrets.env`, like the migrations), which verifies, extracts, migrates
and runs its own verification chain, and exits 1 if any step fails. Then it brings both
tracks to this release's head (MetadataStore, then registry) and starts the service.

- `nova restore` refuses a non-empty home (or, for a pg set, a non-empty database).
  The playbook checks the home first and, without force, stops there: nothing is copied
  and the service keeps running. It does not check the database; with an empty home and a
  non-empty database, `nova restore` refuses after the stop.
  `-e novafabric_restore_force=true` moves the existing data aside into
  `/var/lib/novafabric/home/.pre-restore-<timestamp>/`; nothing is deleted, and a pg
  restore takes a safety dump first. A host that `site.yml` has already started needs it.
- Key members of a set made with `--include-keys` are restored only with
  `-e novafabric_restore_keys=true`.
- If the restore fails, the service stays stopped so it does not serve half-restored data,
  and the error names the step that failed (`Run nova restore`, or one of the two
  migrations). Re-run with `-e novafabric_no_log=false` to see the `nova` output; it never
  prints the DSN.

To rebuild a lost host: run `site.yml` on the new host with the same inventory, then
`restore.yml` with `novafabric_restore_force=true`.

## Uninstall

```bash
ansible-playbook -i inventory.yml uninstall.yml
```

Stops and removes the service and backup units, the virtualenv and the role's nginx site. A later `site.yml`
with another release backs the kept data up before migrating it ([Upgrade](#upgrade)). The data directory,
the backup directory and the user are always kept; `/etc/novafabric` too, unless
`-e novafabric_uninstall_remove_config=true`. Delete the data by hand, and only once you
hold a verified backup elsewhere.

## Linting locally

CI runs exactly these versions through `uvx` (see `.github/workflows/ansible.yml`):

```bash
cd deploy/ansible
uvx --python 3.13 --from "ansible-lint==26.11.1" --with "ansible-core==2.22.0" \
  ansible-lint --offline --strict site.yml restore.yml uninstall.yml roles/novafabric
uvx --python 3.13 --from "ansible-core==2.22.0" \
  ansible-playbook -i inventory.example.yml site.yml --syntax-check
```
