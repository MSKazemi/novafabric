# Backup & Restore Runbook

How to back up and restore a NovaFabric deployment. The first half documents
procedures that **work today** with standard tools; the second half covers the
`nova backup` tooling
([ADR-0181](../decisions.md), accepted
2026-07-16 — `nova backup create`/`verify`, `nova restore` for the **local
profile and the `--profile pg` create path work today (experimental)**;
[ADR-0217](../decisions.md) automates the
pg_restore path — **`nova restore <set> --dsn …`**, profile auto-detected from
the verified manifest (experimental), §1.2;
[ADR-0211 Part B](../decisions.md)
adds the startup schema-skew guard and `nova db upgrade --track`).

What a NovaFabric deployment consists of, and who owns its durability:

| Data | Where | Durability owner |
|---|---|---|
| Registry + local capsules | `$NOVAFABRIC_HOME` (`~/.novafabric/`: SQLite `registry.db`, `capsules/`, legacy `runs/`) and `$NOVAFABRIC_CAPSULE_DIR` when set | this runbook |
| Server/metadata DB | Postgres (or SQLite in local mode) | Postgres tooling + this runbook |
| Capsule objects (WORM) | S3/Azure/GCS/local object store | bucket versioning/replication |
| Signing keys | Cloud KMS (AWS KMS, Azure Key Vault, GCP KMS) / `$NOVAFABRIC_HOME/keys/` | [NovaSeal Key Management](../novaseal-key-management.md) — **never** part of a data backup by default |
| Config | `~/.config/novafabric/server.yaml` (or the `--config` path) + env secrets | this runbook (config yes, secrets via your secret manager) |

---

## Part 1 — What works today

### 1.1 Local mode (SQLite)

**Status: works today.**

SQLite files must not be copied while a writer is active. Stop `nova serve` /
`nova server` and any running capture, then:

```bash
tar czf novafabric-local-$(date +%F).tar.gz \
    ~/.novafabric/registry.db \
    ~/.novafabric/capsules/ \
    ~/.novafabric/runs/
```

`capsules/` is where `nova capture` writes; `runs/` is the other capsule directory
`nova backup` archives (`backup/create.py::_CAPSULE_DIRS`). If `NOVAFABRIC_CAPSULE_DIR` is set, add that directory too: capture writes
there instead of `~/.novafabric/capsules/`. `nova backup create` (Part 2) covers both
automatically.

Restore = with everything stopped, delete `registry.db-wal` and `registry.db-shm`, untar to the
same paths, then verify (see §1.5). If you cannot stop the writer, use `nova backup create`, or
SQLite's online backup (`sqlite3 ~/.novafabric/registry.db ".backup 'registry-backup.db'"`):
both are safe against a live database.

<a id="copy-or-replace-the-registry-file"></a>
**Copy or replace `registry.db` by hand only while the server is stopped.** New commits first go to
`registry.db-wal`, and SQLite reads that file over whatever `registry.db` is beside it. Both servers
move the commits into `registry.db` one to two seconds after the last write (works today), which
narrows the risk and does not remove it:

| While the server runs | Registry idle | Written to a moment ago |
|---|---|---|
| `cp registry.db elsewhere` | complete | **recent commits are missing**, without an error |
| `cp saved.db registry.db` or `mv` | the saved content is served; until the server lets the old file go, about two seconds, requests can fail with "malformed" | **undone or mixed**: the old commits are applied over the saved file, also after the server stops |

The server cannot prevent this. When it sees the file replaced, removed or written over, it logs an error,
`the registry … was replaced while this server runs`. From then until it is started again it does not hold
the registry open. The next request can still apply old commits from `registry.db-wal` to the new file, so
do not go on with that file: stop the server, delete `registry.db-wal` and `registry.db-shm` if they are
still there, put the saved file in place **again**, and start the server. A file overwritten with `cp` while
commits were still in `registry.db-wal` cannot be told from normal work, so there is no error for it.

**Never delete `registry.db-wal` or `registry.db-shm` while the server runs.** Commits that are only in
`registry.db-wal`, those of the last seconds, are lost, and for about a second requests that write can fail
with "disk I/O error". The server then logs `the -wal or -shm file of the registry … was removed or
replaced`; later commits are kept. Restart it.

A normal stop moves every commit into `registry.db` and removes both files, unless one of these errors was
logged or another program has the registry open. After a crash
(not a normal stop), `registry.db-wal` can hold commits: copy it together with `registry.db`, or use
`nova backup create`.

### 1.2 Server mode (Postgres)

**Backup: works today** (standard Postgres operations). **Automated restore:
experimental** (ADR-0211).

```bash
# Backup — either the standard tool directly (password from PGPASSWORD or
# ~/.pgpass, never in --dbname, which `ps` shows to every local user):
pg_dump --format=custom --dbname="host=db user=nova dbname=nova" \
        --file=novafabric-$(date +%F).dump
# …or the verified backup set (adds manifest + hashes + optional DSSE,
# plus the pg_dump version and per-table row counts used by restore
# verification — ADR-0211 D6). NOVA_DSN is read from the environment:
NOVA_DSN="postgresql://nova:…@db/nova" nova backup create --profile pg -o pg-nightly.tar.gz
```

**A `pg_dump` alone is not a full backup of a server.** With `--backend postgres` the server
still keeps its run list, assets, lineage, API keys, service accounts, SCIM users and groups, organizations, workspaces,
webhooks and usage in the SQLite `registry.db` of its home (the server's `db_path`), and uploaded
capsules in its capsule directory. The `pg` profile puts both next to the dump; with the raw tool,
back them up as in §1.1.

The row counts are taken in the dump's own snapshot: one `REPEATABLE READ`
transaction exports its snapshot, counts, and stays open while `pg_dump --snapshot`
reads that snapshot, so restoring a correct dump of a busy server verifies (releases
up to v0.107.0 counted after the dump on a new connection, and reported a mismatch).
Without psycopg the dump runs alone and restore reports count verification as skipped.

`nova backup create` and `nova restore` hand `pg_dump` / `pg_restore` a DSN with
the password removed and pass the password in `PGPASSWORD`, so it never appears
in the client's argv (`/proc/<pid>/cmdline`). Prefer `NOVA_DSN` over `--dsn` for
the same reason: `--dsn` puts the password in `nova`'s own argv. Releases up to
v0.107.0 passed the full DSN as `--dbname`.

Percent-encode special characters in a URL DSN (`@` is `%40`, `/` is `%2F`). A DSN whose
password cannot be located is refused, and so is one whose `host` or `dbname` is itself a
DSN. The passphrase of an encrypted client key (`sslpassword`) and the other secrets of
libpq 18 (`oauth_client_secret`, `scram_client_key`, `scram_server_key`) have no environment
variable, so they do stay in the argv; put them in a libpq service file and name that with
`service=` instead.

**Restore — the automated command (experimental, ADR-0217):**

```bash
nova restore pg-nightly.tar.gz --dsn "$TARGET_DSN"
```

One command runs the whole drill with per-step receipts — the profile is
auto-detected from the verified manifest: verify the set (no skip flag) →
pre-flight (target reachable; **non-empty target refused** without `--force`,
which first takes a `db.pre-restore.pgdump` safety dump) →
`pg_restore --clean --if-exists --single-transaction` into an empty target, or with
`--force` the schema replacement below (failure rolls back — target unchanged) → `alembic upgrade head` on both the MetadataStore and the registry
track (the `pg-migrations` step names each and fails if either fails) → verification (row counts vs the
manifest, RLS re-applied and proven, schema-skew
comparator `ok`, storage check). Exit codes: `0` success · `1` any failure (an
invalid set, missing tooling, a refused non-empty target, or a failed step — the
message and per-step receipts say which) · `2` a manifest-only set whose bucket is
unreachable at the first check, or a usage error (`cli/backup.py`). The DSN is treated as a
secret throughout — never logged, scrubbed from any surfaced stderr.

A pg set also holds the home it was made from (registry snapshot, capsules), and the
same command restores that too: into `--home PATH`, else `NOVAFABRIC_HOME`, else
`~/.novafabric`. A home that is not empty is refused without `--force`. To restore
the database without touching the home of this machine, pass `--home` with an empty
directory.

**`--force` over a database that has tables (works today).** `--force` overwrites
the same database. `pg_restore --clean` cannot drop the inherited constraints of the
partitioned `runs` table, so the restore instead replaces whole schemas: in one
`psql --single-transaction` script it drops each schema the dump's objects live in
(`public`, plus any schema the dump itself creates), recreates `public` with the
owner and grants it had, and replays the dump. Any error rolls the whole script back
and leaves the target unchanged. Other schemas are not touched, but `DROP SCHEMA …
CASCADE` also drops an object elsewhere that depends on one in a dropped schema (a
view in another schema over a NovaFabric table, say). This path needs `psql` on
`PATH` as well as `pg_restore` (the same `postgresql-client` package), at PostgreSQL
17.6, 16.10, 15.14, 14.19, 13.22 or later: those versions open the script with
`\restrict`, which stops psql from running any backslash command a crafted dump might
carry, and the restore refuses a script without it or with any other backslash
command outside `COPY` data. A pre-flight runs all of these checks before the home is
touched, the safety dump is taken or anything is extracted. A dropped schema that
holds an extension (for example the `age` lineage backend's) is refused there too:
dropping the schema would drop the extension, which the dump may not recreate. Restore
such a set into a new, empty database instead. `public` gets back its owner, grants
and comment.

**From the Compose stack (works today; `scripts/compose_nova_smoke.py` runs the backup, and a
restore into a second PostgreSQL, in CI).** From the repository root, with the stack
running. The DSN, the home and the capsule store are set in the container:

```bash
C="docker compose -f deploy/docker/docker-compose.yml"
SET=novafabric-$(date +%F).tar.gz
mkdir -p ~/novafabric-backups
$C exec -T nova nova backup create --profile pg -o /data/nova/tmp/"$SET"
mv "${NOVA_DATA_DIR:-$HOME/novafabric-data}/nova/tmp/$SET" ~/novafabric-backups/

# Restore over the same stack. What is there now is kept in
# <data directory>/nova/.pre-restore-…/, a dump of the database included.
$C stop nova
$C run --rm --no-deps -T -v ~/novafabric-backups:/backup:ro --entrypoint nova nova \
  restore /backup/"$SET" --force
$C start nova
```

The container runs as uid 1000, which must be able to read the set (mode 0600). On a host where
your account is not uid 1000, the data directory is not yours: put `sudo` before `mv`, which
keeps the file owned by uid 1000. Up to
v0.122.0 this restore fails: see the next paragraph.

**Client and server versions (works today).** Restore with a `pg_restore` whose major
version matches the target server, or with the client in the NovaFabric image: it has
version 17, and the Compose stack runs PostgreSQL 16. `pg_restore` 17 or later sends
`SET transaction_timeout`, which a server before 17 rejects, whatever `pg_dump` wrote the
set. `nova restore` then runs the same restore again without that statement, through `psql`
(up to v0.122.0 it failed here, `--force` included). A newer `pg_restore` can send other
settings an older server rejects, and `pg_restore` cannot
read an archive written by a newer `pg_dump`. The restore is a single transaction, so
either case leaves the target unchanged, and the failed step names both versions and
the fix (for example, install `postgresql-client-16`, or run `pg_restore` inside the
server's container). The set records the `pg_dump` version used at backup time.

**Manual fallback (works today, standard Postgres):**

- `pg_restore --clean --if-exists` into a freshly created database.
- **PITR** is delegated to Postgres: enable WAL archiving /
  `restore_command`, or use your managed provider's point-in-time recovery.
  NovaFabric deliberately does not reimplement this
  ([ADR-0181](../decisions.md)).
- After a manual restore, migrate the **registry track** to head:
  `nova db upgrade --track registry --backend postgres` (ADR-0211 D5 — a bare
  `nova db upgrade` migrates the separate MetadataStore tier, **not** the
  database you just restored). Check state before and after with
  `nova doctor --check-storage`.

### 1.3 WORM object stores

**Status: works today** (delegated to the bucket).

Capsule objects live in a content-addressed WORM store. Durability comes from
the bucket, not from copies: enable **versioning + Object Lock** (S3),
immutability policies (Azure/GCS), and cross-region replication per your DR
tier. (On Azure, the object capsule store's adapter accepts a container-level
policy only with `container_policy_retention=True`.) Two properties matter for
restore:

- The store is **rebuildable**: the manifest chain lets NovaFabric re-index
  objects after a metadata-DB restore (`nova rebuild-metadata-db` /
  `nova storage …`; check `nova doctor --check-storage` afterwards).
- Object Lock + legal holds survive account-level mishaps only if the bucket
  policy denies deletion — test this, don't assume it.

### 1.4 Keys — backed up separately, never with data

**Status: works today.** Follow the
[NovaSeal Key Management Guide](../novaseal-key-management.md) (cloud KMS or
software keystore). Two rules this runbook enforces:

1. **No private key ever enters a data backup.** A restored deployment
   without keys can still *verify* everything; it just cannot *sign* until
   keys are re-provisioned.
2. **Crypto-shredded keys stay deleted.** If retention ran `CRYPTO_SHRED`
   ([ADR-0134](../decisions.md)),
   restoring an older key escrow must not resurrect shredded data — check the
   retention decision log before re-importing any archived key material.
   (Retention `crypto-shred` is **experimental**. It destroys a key only for capsules
   captured with `nova capture --pii-subject`, when the policy sets
   `include_capture_capsules: true` and `NOVA_PII_PEPPER` is set; otherwise it records
   `no_dek` or `skipped` — see [Retention scheduler](../cli-reference.md#retention-scheduler-adr-0134).
   Keys destroyed that way or by `nova pii erase` are what this rule protects.)

### 1.5 Verify after restore — restore is not done until this passes

**Status: works today.** The evidence is hash-chained and signed, so a restore
is *checkable*:

```bash
nova doctor --check-storage        # backend, schema revision, migration state
nova seal log verify               # Merkle log integrity
nova ledger verify <run-dir>       # only for capsules anchored with `nova ledger anchor`; others exit 10 (nothing to check)
nova validate <restored-run-dir>   # spot-check capsules
nova verify --ca-bundle <ca.crt.pem> <restored-run-dir>   # sealed capsules: seal + log inclusion
```

`nova verify` needs only the capsule and the public CA certificate. Private keys are not
needed, so it works on a restored host before its keys are re-provisioned (§1.4, §1.8).

Treat any verification failure as a failed restore, not a warning.

### 1.6 Suggested cadence

| Deployment | Backup | Verify |
|---|---|---|
| Laptop / local | tar or `.backup` weekly (before upgrades always) | after every restore |
| Team server (Postgres) | `pg_dump` nightly + WAL archiving (PITR) | restore-drill quarterly, §1.5 after every drill |
| Regulated | provider PITR + replicated WORM bucket + off-site `pg_dump` | scheduled restore drills with evidence retained |

### 1.7 Instance transfer — verified capsule-level export/import

**Status: experimental** (ADR-0141 export + ADR-0207 import, P1).

For moving *capsules* between instances (DR restore of the capsule store,
air-gapped transfer, laptop → team-server migration) NovaFabric has a signed,
verified interchange path that is stronger than tarring directories:

```bash
# On the source instance: signed batch export (+ public key for the receiver)
nova export-blob --dest ./exports/dr-2026-07 --since 2026-07-01 \
    --public-key-out export.pub.pem

# After copying the folder: check the copy itself (its own blobs are read)
nova verify ./copy/dr-2026-07/export-manifest.json --public-key export.pub.pem

# On the target instance: verify + classify first, with zero writes
nova import ./exports/dr-2026-07 --public-key export.pub.pem --dry-run

# Then the real, receipted import (idempotent — safe to re-run)
nova import ./exports/dr-2026-07 --public-key export.pub.pem
```

The import is fail-closed (a tampered or incomplete batch refuses whole, and so
does a member `capsule_id` that is not one plain directory name, so no member can
land outside the store),
idempotent by content address (interrupted imports resume on re-run), never
overwrites a diverged local capsule (collisions are reported, exit 5), and
reindexes lineage + the dashboard runs cache automatically. Every run — dry
runs and refusals included — leaves a receipt under
`$NOVAFABRIC_HOME/import-receipts/` plus an audit entry, so a scheduled
`--dry-run` doubles as a restore drill with retained evidence. See the
[CLI reference](../cli-reference.md#nova-import-source) for exit codes and
flags. This transfers **capsules only** — the asset registry, holds, and
policies still travel via the database backup paths above.

### 1.8 Restore drill — rehearse a single-host recovery

**Status: works today** for the local profile (the drill script and its CI workflow).
The drill does not cover Postgres (`--profile pg`) sets or object-store manifests.

[`scripts/backup_restore_drill.py`](../../scripts/backup_restore_drill.py) runs a complete
single-host recovery through the real `nova` CLI, in a throwaway directory, with synthetic
data only. Use it to rehearse a recovery, or to check that a new release can restore your
current release's sets before you upgrade:

```bash
# this install backs up and restores
python scripts/backup_restore_drill.py --report drill.json
# upgrade rehearsal: the installed release backs up, the new one restores
python scripts/backup_restore_drill.py --backup-nova old-venv/bin/nova --nova new-venv/bin/nova
```

It never touches your real home: `HOME`, the XDG directories, `NOVAFABRIC_HOME` and the
audit log all point into the throwaway directory, and nothing else is inherited except
`PATH` and the locale. Exit `0` means every step passed. Exit `1` names the failed step, and
the directory is kept for inspection. Exit `2` means `--work-dir` was not empty. The steps,
which are also the recovery procedure for a lost host:

1. `nova seal init`, then copy the **public** CA certificate
   (`keys/novaseal/ca.crt.pem`) off the host. The private keys stay behind.
2. `nova register` an asset and `nova capture` a one-line run. Then `nova validate` and
   `nova verify --ca-bundle`. `nova capsule delete` of the sealed capsule is refused,
   which appends one real entry (`run.index_delete_refused`) to the hash-chained audit
   log and changes nothing else. Record the SHA-256 of every capsule file.
3. `nova backup create`. The set must contain no key material: no `keys/` path, no
   `*.pem` or `*.key` file, no `novaseal.yaml`, no `key_material` member. It must
   contain the audit log.
4. `nova backup verify` passes. A copy with one flipped byte fails `nova backup verify`,
   and `nova restore` of that copy is refused with "failed verification" without
   writing a capsule file.
5. Delete the whole host directory: home, audit log, configuration and private keys.
6. `nova restore <set> --home <empty home>`. Every capsule file must match its recorded
   SHA-256. The audit log must come back with the SHA-256 the set recorded and still
   hold the step-2 entry. No `keys/` or `novaseal.yaml` may come back. `nova validate` and
   `nova verify --ca-bundle <saved CA certificate>` must pass with no private key on the
   host, and `nova inspect` and `nova list` must still show the asset.
7. A second `nova restore` into the now non-empty home is refused (exit 1, "not empty")
   and leaves the capsule unchanged.

Step 6 shows what §1.4 promises: a restored deployment can **verify** its evidence without
its signing keys. To **sign** again, re-provision the keys
([NovaSeal Key Management](../novaseal-key-management.md)) or run `nova seal init` for a
new self-asserted identity. Keep the old CA certificate, because capsules sealed before
the loss verify against it.

**In CI (works today):** `.github/workflows/backup-restore-drill.yml` runs the drill on
pull requests that touch backup, registry, NovaSeal or capture-finalization code, nightly,
and on demand. The `drill` job installs this tree's wheel with no extras, the way a user
installs it, and uses it for both sides. The `upgrade` job backs up with the newest
NovaFabric release on PyPI (or the `from_version` input) and restores with this tree's
wheel. Each job uploads its JSON report and per-command logs as an artifact. They contain
only synthetic data and temporary paths. The report's `installs` block says where each
`nova` came from, read from the package's `direct_url.json`: `local-file` for this
tree's wheel, `package-index` for the PyPI release.

**Not covered yet:** a restore with an older release (there is no supported downgrade,
see the [Upgrade Guide](upgrade-guide.md) §7), a failed upgrade, `pg_dump`/`pg_restore`
version handling, sets created with `--include-keys`, and the crypto-shred replay on
restore (the drill's audit log holds no applied shred record, so the replay has nothing
to re-apply).

---

### Unreadable WORM or retention-policy files

**Status: works today.** Deletion fails closed on local WORM state (see the
[CLI reference](../cli-reference.md#nova-capsule-delete-capsule-id)). When a `worm.db` exists
in any registry location — `$NOVAFABRIC_HOME/registries/<r>/`, the legacy
`./.novafabric/registries/<r>/`, or a capsule store's `../registries/<r>/` — but cannot be
read, **every** deletion refuses with `worm_state_unavailable`: `nova capsule delete`,
`DELETE /v0/capsules/{id}` and bulk delete (HTTP 409), the dashboard's
`DELETE /api/runs/{id}`, metadata-index delete, and `nova retention plan|apply|status|explain`
for the registry they are run for. For another registry's `worm.db`, `nova retention` skips each `purge`
and `crypto-shred` with that reason, and still runs `expire-metadata`, which erases nothing.
An unreadable `retention-policy.yaml` refuses `nova capsule delete` and `nova retention` with
`retention_policy_unavailable`; in any registry location it also refuses `DELETE /v0/capsules/{id}`,
bulk delete and the dashboard's `DELETE /api/runs/{id}` (HTTP 409), which read every registry's
policy for `deletion_mode`. Nothing is deleted, and there is no override flag.

PII erasure (`nova pii erase`, the erasure queue, REST erasure) and the restore-time
crypto-shred replay do not read `worm.db` at all: crypto-shred destroys a key, not the
WORM-locked object (ADR-0134 D4, ADR-0062), so they are not blocked by it. The retention
sweep's own `crypto-shred` action does honour WORM locks, those of every registry, and is refused
like `purge`.

Recovery:

1. **Find the file.** The refusal names it and the reason (also logged at ERROR by
   `novafabric.retention.worm_state`).
2. **Stop and keep evidence.** Copy the file (and any `worm.db-journal` beside it) aside
   before changing anything: `cp -p worm.db worm.db.damaged-$(date +%F)`.
3. **Fix the cause.**
   - *Permission denied* — restore the owner/mode the NovaFabric process expects
     (`chmod 600 worm.db`, correct owner).
   - *Locked* — another process holds a write lock; let it finish or stop it, then retry.
   - *Hot journal left by a crashed writer* — open it read-write once so SQLite rolls the
     journal back: `python -c "import sqlite3,sys; sqlite3.connect(sys.argv[1]).execute('PRAGMA integrity_check').fetchall()" worm.db`.
   - *Registry directory is a link that does not resolve* — the storage it points to is
     unmounted or was moved. Mount it again or fix the link; do not delete the link, which
     would make NovaFabric treat that registry's holds and locks as not configured.
   - *Corrupt, empty, wrong file, dangling symbolic link* — restore `worm.db` from the latest
     verified backup set (`nova restore`, or copy the member out of the set and check its
     hash against the manifest). Then re-apply any WORM lock recorded after that backup.
4. **Verify.** `nova retention plan --registry <r>` exits 0 and shows the expected
   `worm_hold` rows; then retry the delete.

Removing the file is **not** a fix: with no `worm.db` anywhere, NovaFabric treats local WORM
as not configured, and every lock that file held stops protecting its capsule. Do it only if
the locks are recorded elsewhere and you have decided they no longer apply, and record that
decision. The local WORM adapter is dev/test-only (ADR-0031); production immutability comes
from the object store's own lock (S3 Object Lock, Azure immutable blob, GCS Bucket Lock).

### WORM locks beside a linked capsule store

**Status: experimental.** `nova restore --force` refuses to replace the link to a capsule store
while a `worm.db` beside the link target (`<target>/../registries/<r>/worm.db`) holds locks that
the home does not have. Put the locks into `<home>/registries/<r>/worm.db`, under the **same**
registry name, then run the restore again. The restore compares the two files itself, so the old
file can stay where it is. Stop everything that writes to either file first.

1. **Choose the file to start from.** If `<home>/registries/<r>/worm.db` exists, back it up and go
   to step 2. If it does not, look in the set: a restore never overwrites a file that is already in
   `<home>/registries/`, so locks that exist only in the set would be left out.
   - The set has `registries/<r>/worm.db` (`tar -tzf set.tar.gz | grep worm.db`): extract that
     member into `<home>/registries/<r>/`, then go to step 2.
   - The set has none: copy the old file with `cp -p` into `<home>/registries/<r>/`, and restore.
2. **Add the old locks.** The later date wins and every hold id is kept:

   ```bash
   sqlite3 -bail <home>/registries/<r>/worm.db <<'SQL'
   ATTACH '/old/registries/<r>/worm.db' AS old;
   INSERT INTO worm_capsules (capsule_id, data, sha256, locked_until, hold_ids)
   SELECT capsule_id, data, sha256, locked_until, hold_ids FROM old.worm_capsules WHERE true
   ON CONFLICT (capsule_id) DO UPDATE SET
     locked_until = max(locked_until, excluded.locked_until),
     hold_ids = trim(hold_ids || ',' || excluded.hold_ids, ',');
   SQL
   ```

   For a capsule that is in both files, the stored copy already in the home is kept.
3. **Restore again**, then check with `nova retention plan --registry <r>`, which shows the
   `worm_hold` rows.

If the old file cannot be read, follow
[Unreadable WORM or retention-policy files](#unreadable-worm-or-retention-policy-files). If it cannot
be repaired, place a hold before you go on, so that nothing it may have locked is deleted:
`nova hold create <r> --reason "worm.db lost"`. Then rename the damaged file (keep it as evidence)
and restore. Release the hold only once you know which locks applied.

If the whole location is away (storage not mounted), the restore is not refused: it places the
`hold-unread-…` hold described under [Part 2](#part-2--nova-backup-tooling), which keeps deletion
refused. Before you release that hold, add the WORM locks found there as in step 2.

### 1.9 Kubernetes (Helm chart)

**Status: experimental. These commands have not been run in a cluster by this repository.**

The image holds `nova` and `pg_dump`, and the chart sets the variables both need. With the
production values `/tmp` is a small in-memory or node-disk volume (1 GiB), and
`nova backup create` collects a set in the temporary directory before it writes the archive. Point
`TMPDIR` and the output at the data volume:

```bash
# mode: server (PostgreSQL). For mode: dashboard (SQLite), leave out `--profile pg`.
kubectl exec deploy/<release>-novafabric -- sh -c \
  'umask 077 && mkdir -p /data/backups /data/backup-tmp &&
   TMPDIR=/data/backup-tmp nova backup create --profile pg -o /data/backups'
```

The data volume needs free space for the staged copy and the archive together. The command prints
the file it wrote. A backup on the volume it protects is not a backup: copy it out, check the
copy, then delete it from the volume. It holds every capsule and a database dump, so keep it
private.

```bash
(umask 077 && kubectl exec deploy/<release>-novafabric -- \
  cat /data/backups/nova-backup-<set_id>.tar.gz > nova-backup-<set_id>.tar.gz)
nova backup verify nova-backup-<set_id>.tar.gz
```

Signing keys are not in the set (§1.4). The chart has no restore job, and a restore on Kubernetes
has not been rehearsed: `nova restore` needs the application stopped and write access to the data
volume. A storage snapshot of the volume plus a PostgreSQL backup from your database service is
the other route.

## Part 2 — `nova backup` tooling

Governed by [ADR-0181](../decisions.md)
(accepted 2026-07-16); the underlying spec is in the maintainers' internal design notes and is not
published.

**Works today (experimental):**

- `nova backup create [-o PATH] [--home PATH] [--profile local|pg]` —
  one-command backup set (`.tar.gz`). The default `local` profile
  (`local-full`): registry snapshot via the SQLite **online-backup API** (safe
  against a live writer), the capsule directories, and a secret-redacted
  config. `--profile pg` (`pg-dump`) additionally runs
  `pg_dump --format=custom` against `--dsn` / `NOVA_DSN` /
  `NOVAFABRIC_POSTGRES_DSN` and adds the dump as a member — the DSN is treated
  as a secret: never logged, never stored; the manifest records only the
  redacted `host/dbname` (`db_target`). Either way the manifest is DSSE-signed
  when a local NovaSeal profile is configured (honest
  `signing_status: "unsigned"` otherwise), and key material is excluded by a
  normative deny-filter — never by convention. The filter goes by name, so it
  also leaves out a capsule's own `*.pem`, `*.key`, `.env`, server token files
  and anything under a `keys/` directory. The coverage row
  `capsule-files-excluded` counts them and names the first ten: a restore does
  not bring them back, so keep your own copy (works today). Files under the home are
  copied without following a symbolic link: a link is refused, not copied. A store that exists but cannot
  be snapshotted (a corrupt or locked SQLite file) or read (an audit log the
  backing-up user cannot open) fails the backup: exit 1 and the
  `ops.backup.failed` alert, never a partial set. The archive is written whole
  or not at all: it is built in a hidden `.<name>.<random>.partial` file beside
  the target and renamed into place only when complete, so a failed create
  leaves no truncated set and never overwrites an earlier set at that path.
- `nova backup verify <set.tar.gz>` — offline integrity check: every member's
  SHA-256 against the manifest plus the DSSE signature when present. Exit 1 on
  any mismatch, on a set that lists no members, on an archive entry the manifest
  does not list (an added file, or a second entry under a listed name;
  directory entries are ignored), and on an archive that cannot be read at all (truncated,
  corrupt, or a manifest that is not UTF-8 JSON). The manifest is read up to 64 MiB,
  or 256 times the size of the set's file where that is more. `nova backup create`
  checks the same limit and writes no set over it (exit 1, `No set was written`),
  which takes very many files with long names and little content. No live deployment, network, or private keys required. Member
  paths, the set id and the profile come from the set and are printed as typed,
  never as terminal markup (this applies to `nova restore` output too). The
  signature is checked under the key the set itself carries, so it shows the set
  is unchanged since that key signed it, not who signed it; the output names the
  signer key for you to compare with your own (CLI reference, `nova backup
  verify`). A set whose manifest says `unsigned` is reported as unsigned.
  **`--signer-key <PEM public key | PEM certificate | sha256:fingerprint>`
  (experimental, ADR-0331)** pins the signer: the set then passes only if a
  signature that verifies on its own was made with that key, compared on the
  SubjectPublicKeyInfo (certificate validity dates play no part). Another
  signer, an unsigned set or a broken signature exits 1 naming both keys; an
  unusable key file or malformed fingerprint exits 2 without checking the set.
  Keep the pinned fingerprint where whoever can write the backups cannot also
  change it.
- `nova restore <set.tar.gz> [--home PATH] [--force]` — **local profile**:
  runs the spec's normative order — verify the set (no flag to skip it) →
  prepare the home (a non-empty home is refused without `--force`; with it,
  existing data is moved aside into a timestamped `.pre-restore-…/` directory,
  where `registry.db` is closed to other users (a link keeps its target as it is),
  one per restore (works today: a second restore in the same second adds `-02`),
  never deleted) → path-traversal-safe extraction (a set that lists one path as
  both a file and the parent of another member, such as `registries` and
  `registries/a.db`, is refused before the home is touched, and so is a member whose path
  and origin do not have the form `nova backup` writes, such as a home member under
  `external/`) → migrations to head →
  **crypto-shred replay** (every applied `CRYPTO_SHRED` in the retention
  decision log is re-applied against the restored DEK store, so shredded data
  cannot be resurrected from an older backup) → the §1.5 verification chain
  (doctor storage check + `seal log verify` when a Merkle log exists). The
  restore reports ok **only when verification passes**; exit 1 otherwise. A
  `local-full` set that leaves no `registry.db` in the home fails the storage
  check; only a `pg-dump` set, whose metadata is in Postgres, may lack it.
  `--signer-key` (experimental, ADR-0331) adds the same signer pin to the first
  step: a set signed with another key is refused before the home is touched.

  The replay destroys a key only on evidence it can check (works today). A
  decision log whose audit hash chain does not verify contributes no record, and
  the step fails. The chain is unkeyed: it catches an edited or appended line,
  not a writer who rewrites the whole chain. Every decision log that exists is
  chain-checked, whether or not it holds a shred record, so a log written
  outside the audit chain writer fails the step; the step names the log, its
  first broken line and the reason (see
  [Decision log chain breaks](#decision-log-chain-breaks)). A record's erasure receipt must be a
  regular file named `<item_id>.receipt.json` for that record, or
  `shred.<record_id>.receipt.json` where a sweep could not safely use that name; a symbolic link
  or another item's receipt makes the record unresolvable, and the step fails (the one exception,
  for a further capsule of one shred, is below). So does a record with
  reason `receipt_not_written` whose receipt no `dek.db` note or file gives. A sweep that was killed
  between destroying a key and writing its record leaves a note in `dek.db` and no record; the replay
  reads it ([A shred that is not on record yet](#a-shred-that-is-not-on-record-yet)). When one sweep
  shreds a subject with several capsules, the later records (`already_shredded`) name the receipt of
  the first; they count as repeats when the record that owns the receipt is in the logs too.
  When it is not, the receipt is read for such a record if it lists the record's capsule, has
  the name of a capsule that it lists, and names a key of the restored store by its fingerprint.
  A receipt written by v0.122.0 or earlier lists the first capsule only, so without the record of the
  shred it proves nothing for the others, and the step fails.
  A subject captured again after its shred has a new key, which is **kept**: only a key with the
  fingerprint in the receipt, or one made before the time in the receipt, is destroyed. When neither
  can be shown, the key is kept and the step fails (see
  [A key that cannot be told from a newer one](#a-key-that-cannot-be-told-from-a-newer-one)).
  **Legal holds win.** If any hold is active, in the deployment's hold store or
  in the restored home's `registries/`, no resurrected key is destroyed and the
  step fails, naming the holds. Destruction cannot be undone, and only a person
  can decide what the hold requires. Release the hold, or establish that it does
  not cover those subjects, then restore again.

  **Erasures outside the retention sweep are replayed too** (works today,
  new in v0.111.0; a DEK protects only PII captured with `--pii-subject`). `nova pii erase`, `POST /api/compliance/pii/erase` and the erasure
  queue log a completed erasure as an `erasure.request` audit entry carrying
  `dek_fingerprint`, a domain-separated SHA-256 of the destroyed key, and, when the
  erasure destroyed further keys of the subject (copies of an earlier row in
  `dek-row-backups/`), theirs in `other_dek_fingerprints` (experimental). The entry never
  names the subject, and needs no `NOVA_PII_PEPPER`. The replay fingerprints
  every restored DEK row and destroys any whose fingerprint was logged, under
  the same chain and hold rules. Before this, a backup taken before such an
  erasure brought the key back and the restore reported success. A key the replay must destroy
  but cannot (the DEK store is unreadable or read-only) fails the step.

  **A completed erasure without a logged fingerprint is not undone in silence**
  (experimental, new in this release). This is an erasure logged before v0.111.0, or
  one recorded only in the erasure queue `erasure.db` because its audit entry could not
  be written. When there is one, the restore adds an `erasure-record-check` step. The
  queue is read from the restored home and from `$NOVAFABRIC_HOME`:
  - If a verified audit entry carries the hash of a queue receipt, and the restored key of
    that receipt's subject is older than the erasure, the key is destroyed again. An
    active legal hold stops this and fails the step. A key made after the erasure is a
    new one and is kept.
  - If only the queue row says so, nothing is destroyed. When the subject's older key is
    back, the step fails and names the request id. `nova pii erasure-queue list` shows the
    requests; run `nova pii erase` again for those subjects.
  - If an entry names no key and no receipt explains it, the step fails when the erasure
    is newer than the set and the restored store holds a key older than the erasure. The log
    does not name the subject (by design), so the step gives the entry's id and time.
    Take the subject from your own records, the receipts `nova pii erase --output` wrote
    or `$NOVAFABRIC_HOME/evidence/erasure/`, and run `nova pii erase` again. Restoring the
    same set again fails again: the log entry stays as it is. A set taken after the
    erasure is not affected.
  - If a row of the queue cannot be read, the step does all of the above for the others, and then fails, unless
    the row shows a subject that has no key in the restored store
    ([what to do](#an-erasure-request-that-cannot-be-read)).

  **Which keys it destroyed and which it kept is in the audit log** (experimental). For each key in the
  restored `dek.db` that a shred record, an erasure entry or the queue names, the restore appends one
  `restore.key_replay` entry to the log it writes to, and a `key-replay-record` step gives the numbers.
  `outcome` is `destroyed`, `kept` or `failed`, and a kept key has a `reason`: `newer_key`, `cannot_be_told`,
  `not_proven` (only the queue names the erasure), `legal_hold_active`, with `hold_ids`, or `holds_not_locked`
  (experimental): the legal holds could not be locked against a placement, so the key was kept, the step
  failed and names the lock file. The restore takes the same lock as
  [every other key destruction](../cli-reference.md#hold-and-running-delete) before each key: a hold placed
  meanwhile waits, and says that it did. The entry names
  the key by `dek_fingerprint`, the evidence by `record_id` or `request_id`, and the restored `home`; it
  never names the subject. `key_text_may_remain: true` beside `destroyed` means that another program began to
  read `dek.db` meanwhile, so the text of the key can stay in the file until every program that uses it is
  stopped; the step says so too. `other_key_copies_kept` beside `destroyed` is the number of files in
  `dek-row-backups/` that hold another key under the subject's name: the restore keeps them. It deletes only
  the copies of the key that it destroys, and does not compare the other keys with the erasure records, so
  check these files yourself. A key that nothing names has no entry. When the log does not take an entry, the
  step fails and prints it: keep that line.

  An erasure destroys the subject's key and deletes no capsule, so the restore removes no
  capsule for it. An erasure whose audit entry could not be written is still noted in
  `dek.db`, and a restore reads that note (experimental; see
  [An erasure or shred that is not on record yet](#a-shred-that-is-not-on-record-yet)).
  If that file is lost before the entry is written, keep the receipt, and erase again
  after restoring an older set.
- `nova restore <set.tar.gz> --dsn <target> [--force] [--home PATH]` —
  **pg-dump profile (experimental, ADR-0217)**: the automated §1.2 restore,
  auto-detected from the manifest — verified set, pre-flight + safety dump,
  single-transaction `pg_restore` (with `--force` over tables, a single-transaction
  `psql` schema replacement; needs `psql`), alembic-to-head, row-count + RLS + storage
  verification, per-step receipts. Home members in the set restore alongside
  (with crypto-shred replay, same as the local path).

**Coverage (ADR-0216 — works today):** the `local` profile backs up these
local stores (the ones it does not carry are listed below): `registry.db` (restored 0600),
`capsules/`, `runs/`,
`incidents.db`, `metadata.db`, `dek.db` (sensitive; restored 0600),
`tsa_nonces.db`, `registries/` (legal holds, WORM locks, retention policies;
restore adds missing files and never overwrites a live one, even with `--force`
([how a live one is merged](#files-the-home-already-has));
new in this release), `novaseal-merkle.db` (when local — a Postgres-backed seal
log is skipped with a signed coverage row: it is in a set only when `--profile pg` dumped
the database that holds it;
a home `novaseal.yaml` that cannot be parsed makes the row `skipped` with
that reason, never `absent`),
`seal/ratchet/` (sensitive; epoch regression is burned on restore),
`dashboard.duckdb` (DuckDB-native snapshot; skipped honestly when a live
`nova serve` holds the writer lock), `dashboard-audit.jsonl`, `spool/`, `scores/`
(scores of sealed capsules), the
hash-chained audit log (restored 0600), and a secret-redacted config. Earlier seal logs that
`novaseal.yaml` lists in `previous_merkle_dbs` are **not** taken: the `seal-previous-logs`
coverage row names them and `nova restore` repeats it, so back them up yourself. The signed manifest
carries a **coverage table** — absences and skips are recorded evidence,
never silence. `dek-row-backups/`, the copies of key rows that
[`nova pii dek-rows`](../cli-reference.md#nova-pii-dek-rows) makes (experimental), is left out on purpose: the files hold keys. `restore --force` moves a database's `-wal`/`-shm`/`-journal`
files aside together with it.

**What a restore does not undo (experimental).**

- **Removed access.** The set's `registry.db` replaces the one that holds the server's API keys,
  token revocations, SCIM users, service accounts and webhooks. The `access-revocation-replay` step
  removes again what is on record as removed: revoked and rotated API keys, revoked offline tokens,
  deactivated and deleted SCIM users, disabled service accounts and webhooks. A SCIM user that was
  provisioned after the set was taken and then deactivated is added as an inactive user, so its keys
  and tokens stay refused. It reads the registry that the restore replaced, those that earlier
  `--force` restores moved aside, and the one of the home that `NOVAFABRIC_HOME` names. It does not
  repeat a removal that was undone later (a user created or reactivated again, a webhook enabled
  again, a rotation taken back), as far as the replaced registry, the one the deployment uses now or
  one moved aside since the set was taken shows it. A registry that shares no record with the set's is taken for another deployment's:
  its SCIM users are not compared, and the step names it.
  A removed role, membership, SCIM group membership or webhook leaves no record: the step names those
  that one of those registries no longer had, and you
  remove them again before you start the server. It also names a registry that it could not read.
  Without any of these registries (a restore on a new machine), revoke again what you revoked after
  the set was taken.
  The step runs also when a restore stops at an error after it wrote the set's files, or when
  `pg-restore` fails. Do not use that home all the same.
  The step also warns when every subject with the `admin` role is de-provisioned. Without OIDC, make
  another person admin, naming the restored registry:
  `nova server assign-role NAME admin --db-path HOME/registry.db`, then
  `nova server api-key create --owner NAME --roles admin --db-path HOME/registry.db`.
- **Retention purges.** A capsule that `nova retention apply` purged after the set was taken is
  not restored, and neither are its stored scores or its rows in the restored `registry.db` and
  `metadata.db`. The `extract` step names it, and the `capsule-erasure-replay` step reports the
  rows. It stays in the set file. The purges are read from the decision log, including the live
  logs earlier `--force` restores moved aside, in the home being restored and in the one
  `NOVAFABRIC_HOME` names, so keep those directories. A purge recorded
  nowhere the restore reads (a lost log, or one that could not be written) cannot be honoured.
  A `nova capsule delete` or API delete is an ordinary delete: the restore brings the capsule
  back. A live capsule store that holds a newer capsule under a purged id is treated like any
  other data newer than the set. A restored PostgreSQL database may hold rows for a purged
  run again; delete them there. A manifest-only restore removes the same rows from its restored
  `registry.db`. Its `nova-metadata-rebuild.db` lists what the bucket holds, and a purge deletes
  nothing there.
  - **Shared runs.** Lineage and metadata rows stay when another capsule in a restored store has the
    purged `run_id`, as they did at the purge. If rows stay only because a capsule's manifest does
    not say which run it has, the `capsule-erasure-replay` step names that capsule and the restore
    ends as failed. Delete the run's rows from `lineage_edges` and `lineage_nodes` in `registry.db`
    and from `runs`, `capsules` and `signatures` in `metadata.db`. If the capsule is not from the
    set, you can instead repair it and restore again.
  - **The knowledge graph.** After such a purge, the graph files and the ingest tracker in the
    set (`<capsule store>/.nova/kg/`, or the place in a capsule store that `NOVA_KG_PATH` names) are
    **not** restored, because they can hold the erased runs. The `extract` step names them. Ingest
    the restored capsules again: `nova serve` does it, or run
    `nova kg ingest --all --path <graph file>`. Counts that did not come from capsules
    (`--source nats`) are not rebuilt; they stay only in the set.
- **Legal holds beside a linked capsule store.** Older servers wrote holds beside the store. When
  `--force` replaces a link on the way to a store (`<home>/capsules`, `<home>/runs` or the
  configured one), the active holds there are first copied into
  `<home>/registries/`, and the `prepare-home` step says so. If such a location cannot be read
  (storage not mounted), a hold named `hold-unread-…` is placed instead and keeps deletion
  refused: check the holds and WORM locks there, then `nova hold release <id>`. Retention
  policies kept beside the old store are **not** copied; the step names the ones it can see, and
  you move them into `<home>/registries/`.
- **WORM locks beside a linked capsule store.** Nothing reads a `worm.db` beside the old link
  target once the link is replaced. The restore is therefore refused, before anything changes, when
  such a file has an unexpired lock or a legal hold that `<home>/registries/<r>/worm.db` of the same
  registry does not have, or when it cannot be read. The refusal names the file. See
  [WORM locks beside a linked capsule store](#worm-locks-beside-a-linked-capsule-store).
- **Broken links.** If a file would be restored through a link that does not resolve, and the
  restore would not move that link aside, it is refused before anything changes.

**Erasure and import records (experimental, new in this release):** `evidence/erasure/`
receipts (restored 0600), the erasure queue `erasure.db` (restored 0600) and
`import-receipts/`. Restore adds the missing ones and never overwrites a live one,
even with `--force` (see below). Crypto-shred replay reads a receipt from the restored home when
the absolute path in the audit log no longer exists, and after that from the present
home (`NOVAFABRIC_HOME`): see
[A shred whose receipt is not found](#a-shred-whose-receipt-is-not-found).

#### Files the home already has

`restore --force` moves most data aside, but not the files under `registries/`, the erasure
receipts, `erasure.db` or `import-receipts/`: those in the home are newer and are never
replaced. Where the set's copy differs, the restore applies it as follows (experimental).

| File | What the restore does |
|---|---|
| `registries/<r>/holds.jsonl` | Appends the holds that the live ledger lacks. A hold that is active in either stays active. A hold released after the set was taken stays released. |
| `registries/<r>/worm.db` | Adds missing locks, keeps the later `locked_until` and every hold id. Stored bytes are never replaced. |
| `erasure.db` | Adds missing requests and finishes a live open request that the set has finished. A finished request is not changed. |
| anything else (a retention policy, a receipt), or one of the above that cannot be read or merged | Keeps the live file and fails the restore. |

The `extract` step names what was merged. When something could not be applied, a failed
`live-state` step names each file and why, the other steps still run, and the command exits 1.
Extract the set's copy into an empty directory (`tar -xzf <set> <path>`), compare it with the
live file and apply by hand what you need. Running the same restore again fails again for as
long as the two files differ.

**Not in a `local` set**, and named in its coverage table: `tokens.jsonl`,
`.serve-token` and `.server-token` (issue new ones after a restore);
`url_registry.yaml`, `promote-signers.yaml` and `evidence-trusted-keys.pem` (keep your
own copy); signing keys unless `--include-keys`; and legal holds kept in the legacy
`./.novafabric/registries/` or `<capsule store>/../registries/` locations (move them to
`$NOVAFABRIC_HOME/registries/`). `config.yaml` travels only as the secret-redacted
`config.redacted.yaml`, which restore does not rename back.

**Backups of v0.122.0 and earlier hold no `registries/`** and do not say so: no legal hold, WORM
lock or retention policy is in them. Nor are `sessions/`, `replays/`, `evidence/` (the signed bundles
exported from the dashboard) and `promote/`. `nova restore` prints a warning on stderr for such a set and goes
on. A capsule on hold in the old home is then on hold only if the target home's `registries/` has
that hold. Copy `registries/`, `sessions/`, `replays/`, `evidence/` and `promote/` from the old home before you delete anything.
`nova restore` also warns when the set's coverage table says that legal holds in a legacy location were
left out, or could not be looked for (`legacy-holds: skipped`), and names the location.

**Also not in a set, and named only when present (works today):** `sessions/`,
`evidence/` (other than the erasure receipts), `replays/`, `dashboards/`,
`exports/`, `policy/`, `promote/` (signed proposals and approvals), `legal_hold/`, `compliance/`, `object_store/`, `otlp-logs/`,
`otlp-requests/` (without it, an OTLP request sent again after a restore makes a second
capsule) and `jobs.db`. The `home-stores-not-backed-up` coverage row lists the ones that
hold files; back them up yourself. A `stores-outside-home-not-backed-up` row names the
stores that hold files outside the home: those a variable moved there (for example
`NOVAFABRIC_EVIDENCE_DIR`, `NOVAFABRIC_SESSION_DIR` or `NOVAFABRIC_DB_PATH`), and the signed
promotion bundles in `~/.local/share/novafabric/promote/` when `NOVAFABRIC_HOME` is not set.
Run the backup with the server's environment, or it cannot know about them. A configured capsule store that is not there
(an unmounted volume) is named by a `capsule-store-missing` row, and a `--tenant`
with no run chain is named in the `object-store` row. The command still exits 0,
so read the coverage table.

**A metadata store in another Postgres database (works today):** `--profile pg` dumps the
one database that `--dsn`, `NOVA_DSN` or `NOVAFABRIC_POSTGRES_DSN` names. The
MetadataStore tables are in the database that `NOVAFABRIC_METADATA_DSN` names (`nova server`
adds no run to them today, see
[what is stored where](server-deployment.md#what-is-stored-where)). When
`NOVAFABRIC_METADATA_BACKEND=postgres` and that DSN is not the dumped one, a
`metadata-postgres` coverage row says that the metadata store is not in the set, with host and
database name only. Two spellings of one database also give the row. Run the backup with the
server's environment, or the command cannot know about that database.

**Capsule store outside the home (works today):** `nova backup create` finds
capsules the way `nova capture` writes them — `$NOVAFABRIC_CAPSULE_DIR` when
set, else `<home>/capsules`. A store outside the home (the Docker layout keeps
capsules in `/data/capsules`) is archived under `external/capsule-dir/`
(member origin `capsule-dir`, manifest schema 0.2.1), and the `capsules`
coverage row names the directory. `nova restore` puts those capsules back by
the same rule on the target: into `$NOVAFABRIC_CAPSULE_DIR` when set there,
else `<target home>/capsules`. An existing capsule file is never overwritten
without `--force`, which moves it aside under `.pre-restore-…/external/capsule-dir/`.

**Image run without Compose (experimental):** the image does not set
`NOVAFABRIC_CAPSULE_DIR`, and `docker exec` does not inherit what the entrypoint sets.
For a dashboard-mode container, pass both variables:

```bash
docker exec <container> env NOVAFABRIC_HOME=/data/nova NOVAFABRIC_CAPSULE_DIR=/data/capsules \
  nova backup create -o /data/nova/
```

If `<home>/../capsules` holds capsules that a set does not carry, `nova backup create`
now adds a `capsules-beside-home: skipped` coverage row naming that directory. It does
not include them by itself. The default `~/.novafabric` home is not checked.
Before this fix a Docker deployment's set recorded `capsules: absent`.

**Required capsule directories (works today, new in v0.110.0):** a set holds
regular files only, so an empty directory is never in it. A plain `nova capture`
often leaves `inputs/` (and sometimes `outputs/`) empty, and `nova validate` requires
both. After extraction, `nova restore` therefore recreates a missing `inputs/` or
`outputs/` directly under each restored capsule: a directory under `capsules/`,
`runs/` or the external capsule store that holds a restored `capsule.yaml`. A
capsule nested inside another capsule's files is left alone. An existing entry of
either name is never touched, and nothing is created anywhere else. The `extract`
step's detail counts the directories it recreated. The manifest format is unchanged,
so this also repairs sets made by v0.109.0 and earlier, and older binaries still
read new sets. With the v0.109.0 binary, a capsule restored from such a set fails
`nova validate` with `missing directory: inputs`; `mkdir <capsule>/inputs` repairs it. From
v0.111.0, `nova validate` itself treats an absent `inputs/` or `outputs/` as empty (a file at
that name is still an error), so a capsule copied through git, a zip tool or an object store
validates too.

> **Custody note:** because `dek.db` (raw per-subject DEKs) travels in the
> default set, a backup set is a **sensitive artifact** — store it encrypted
> at rest with restricted access. Crypto-shred replay on restore destroys again
> every key the audit log records as destroyed — sweep shreds and fingerprinted
> erasures alike. Besides the current audit log, the replay reads the logs that `--force`
> restores moved aside under `.pre-restore-*/external/audit/` of **two homes only**: the one being
> restored and the one `NOVAFABRIC_HOME` names. Keep those directories. A
> completed erasure without a logged fingerprint is destroyed again only when a queue
> receipt proves which key it was; otherwise the restore fails and names it.

**A log moved into any other home is not read.** A restore with `--force` into a third home moves
the live audit log there (all homes of one user share it unless `NOVAFABRIC_AUDIT_LOG_PATH` says
otherwise). If a shred or a purge is on record only in that copy, a later restore elsewhere brings
the data back and reports success. After such a restore, and before you restore into another home,
copy (do not move) the third home's `.pre-restore-*/external/audit/audit.jsonl` to
`<target home>/.pre-restore-from-another-home/external/audit/audit.jsonl`.

**Key policy (ADR-0216 D4):** signing keys (`keyring`, `novaseal.yaml` +
PEMs) stay excluded by default. A full-DR set needs the **dual opt-in**:
`nova backup create --include-keys` AND `nova restore --restore-keys`. Both
commands print custody warnings; see `docs/novaseal-key-management.md`.

What `--include-keys` takes (works today): the keyring, `novaseal.yaml`
(`NOVAFABRIC_SEAL_CONFIG` when set, else the home's), and the `key_path` and
`cert_path` files it names. When the two share a file name, the certificate is
stored and restored with a `cert_path-` prefix. It does **not** take other files
under `<home>/keys`, such as the evidence-signing key; the `keys` coverage row
names them, and is `skipped` when a configured key or certificate file is not
there. A manifest-only set holds no keys. Read the row before you rely on a set.

Where `--restore-keys` puts them (experimental): a `key_path` or `cert_path` that the
restored `novaseal.yaml` names inside the target home is written there (`--force` moves a
file already there aside). Nothing is written outside the home; such a file lands in the home
root. The `seal-config` step then fails the restore when `novaseal.yaml` names a file that is
not there or is not the one backed up, or names a missing `merkle_db`, or when capture reads
another configuration (`NOVAFABRIC_SEAL_CONFIG`). That is usual for a restore into a home at
another path: change the paths in `novaseal.yaml`, or move the files. The local CA of
`nova seal init` (`ca.crt.pem`, `ca.key.pem`) is not in a set; the restore says so.

**Automated pg restore (ADR-0217 — works today):** `nova restore` now
restores `pg-dump` sets: a non-empty target DB is refused without `--force`
(which first writes `db.pre-restore.pgdump` into the `.pre-restore-…/`
directory), then `pg_restore --clean --if-exists --single-transaction
--no-owner --no-privileges` into an empty target, or with `--force` over tables the
dump's schemas replaced and the dump replayed in one `psql --single-transaction`
script (failure rolls back — target unchanged), `alembic
upgrade head` on the MetadataStore and registry tracks, manifest-anchored row-count verification, and RLS
re-application + proof. The manual §1.2 procedure remains the fallback for
very large dumps (`--jobs` parallel restore is incompatible with
`--single-transaction`).

**Manifest-only profile (ADR-0216 D6 — works today):** `nova backup create
--profile manifest --backend s3` records, per (tenant, run), the chain head
version + head-commit hash (hash linkage pins the whole chain — the
countermeasure for chain logs not being WORM-locked), the newest checkpoint,
and a secret-free backend fingerprint. Given the client's WAL (`--wal-db PATH`),
create **refuses while it has pending or dead-lettered un-chained uploads**
(`--allow-pending-wal` overrides and records the gap); without `--wal-db` the WAL
is not checked and the command prints so. A bucket that cannot be listed, a
head that cannot be read, or (`--deep`) a chain that fails integrity fails the
create (exit 1), naming the run. Before writing anything, restore
applies the local restore's member checks (no absolute or `..` path, no key
path, regular files only, no path that is both a file and a directory) and requires the manifest to list the object-store
listing. It then verifies every pinned head as an *ancestor* of the live
chain and rebuilds the metadata DB from the chain (ADR-0175 path) into
`nova-metadata-rebuild.db`; `--force` moves an older file of that name aside
with the other data. The set holds no `dek.db`; the recorded crypto-shreds and erasures
are replayed on one already in the home, with the same `restore.key_replay` entries as
a local restore. It exits **2** when the bucket is unreachable at the first
check, before anything is written. When the store is lost later (two runs in a
row get no answer, or the login is refused; a damaged object fails only its own
run, also next to another one), the steps that
need it fail, the others run, and it exits **1**. The chain check and `--sample` also
stop after two server errors (5xx) in a row; the rebuild tries every run. Note there is no global point-in-time
cut across runs — each chain is individually consistent (append-only makes
this safe).

**Honest limits:**

- Live-Postgres verification of the automated pg restore is exercised by a
  testcontainers integration test; on hosts without Docker + the Postgres
  client tools it skips — **run a restore drill against a real DSN before
  relying on it**.
- `--single-transaction` holds the whole dump in one transaction — for very
  large DBs use the manual §1.2 procedure with `--jobs`.
- Ratchet epoch-regression detection depends on the restored epoch registry;
  if the registry itself was lost, regression is undetectable — operators
  SHOULD rotate once after any restore.

### A key that cannot be told from a newer one

**Status: experimental**, like the crypto-shred itself.

`nova restore` fails the `crypto-shred-replay` step with `the key found for item(s) <run> cannot be
told from one made after the shred and was kept`. The log says that a sweep destroyed the subject's
key. The restored key store holds a key of that subject, and nothing shows whether it is that key:

- **Shredded, captured again, backed up, shredded again**, and the old home is gone: the set holds
  the receipt of the first shred only. The key in the set is the one the second shred destroyed.
- **A capture ran in the moment the sweep finished**, after the key was destroyed and before the
  log record got its time. The key is new and in use.
- **The receipt or the key has no usable time**: either is possible.

The step also fails with `a sweep recorded for item(s) <run> found no key although the key kept here
was made before it`. A sweep that shreds a subject over several capsules logs, for each further
capsule, that it found the key gone, and so does a later sweep of a capsule whose key is already
gone. Here such a record is later than a key that the shred in the
receipt leaves in place, so a shred may be missing from the log. If that record is this
deployment's, the key is the destroyed one: destroy it with the command below. If another deployment
that writes to the same log made it, keep the key.

A record of a later sweep of the same capsule counts this way when the receipt at its logged path is
gone (the home was moved, or the host lost) or is inside the home being restored: the receipt that
the restore then reads may be an older one from the set. A log written by v0.122.0 or earlier can
hold such a record for a subject that had a key: up to that version a sweep took any receipt of the
capsule's name. Then keep the key.

The key stays, because a destroyed key cannot be brought back. The files of the set are in the home.
**What to do:** compare two times.

- **The subject's last shred:** the newest `retention.action` entry in the audit log, for any capsule
  of the subject, with action `crypto-shred`, outcome `applied` and a reason other than `no_dek` or
  `already_shredded`.
- **The set:** `created_at` in its `manifest.json`.

If that shred ran while the set was being made, or the clocks of the hosts involved differ, keep the
key and decide by hand. Otherwise:

- **The shred was logged after the set was taken:** the key in the set is the destroyed one. Destroy
  it in the restored home before anything reads it:
  `NOVAFABRIC_HOME=<restored home> nova pii erase <subject> --retention-months 0`. Without the
  option a key used within the retention window is kept (deferred).
- **The shred was logged before the set was taken:** the key was made after the shred. Keep it.

Asking only whether the subject was captured again is not enough: it can have been captured again and
the set can still hold the key that a later shred destroyed. A restore that reads the same log and set
fails the same way again.

### A shred whose receipt is not found

**Status: experimental**, like the crypto-shred itself.

A set taken before a shred has no copy of its erasure receipt, and the audit log records the
receipt's absolute path. After the home was moved or renamed, that path is gone. The replay then
reads the file of the same name from the restored home, and after that from the present home,
the one `NOVAFABRIC_HOME` names. So a restore into another directory needs `NOVAFABRIC_HOME` to
name the home the deployment uses now, however often it was moved before.

An audit record does not name the data subject, so a receipt from the present home is used only
when all of this holds:

- It lists the capsule of the record.
- Its time is within five minutes of the time in the record of the shred.
- No second shred in the logs has a receipt of that file name (the same capsule name shredded
  twice).
- It names a key of the restored key store: a key of its subject there has its fingerprint, or
  this restore has already destroyed that key.
- For a record that found the key already gone, the logs hold the record of the shred itself,
  with a receipt of the same file name. The path can differ: a sweep that runs after a move logs
  the receipt where it is then.

A receipt that lists several capsules is stored under the name of one of them. When the log lacks
the record of the shred, a later record of another of those capsules is answered by that receipt
only at its logged path or in the restored home, not from the present home, and only when the
receipt names a key of the restored key store by its fingerprint. A capsule name can be in two
deployments, so the list alone does not show whose shred it was.

**Such a restore fails for a set taken after the shred**, also when the receipt is the right one:
the set holds no key that the receipt names (it holds none of the subject, or a newer one). The step
says `is of the shred of another capsule`, and every restore that reads this log fails the same way.
In the restored home, with `NOVAFABRIC_HOME` set to it:

1. `nova pii status <capsule>` (with `NOVA_PII_PEPPER`, if the capture used one) says whether the
   home holds a key for the subject of the capsule. If it holds none, there is nothing to destroy.
2. If it holds one, find out when the shred ran. The log only shows that it ran before the records
   that the step names. A key from a set taken after the shred (`created_at` in its `manifest.json`)
   is in use: keep it.
3. Otherwise destroy it with `nova pii erase <subject> --retention-months 0`. Take the subject from
   the capsule or your own records, not from that receipt.

Otherwise the `crypto-shred-replay` step fails, with `record(s) unresolvable` or `does not name a
key of the restored store`. The restore does not guess which key to destroy. So it also fails for
a receipt without a fingerprint, for a set taken before the subject had a key, and for a subject
that was shredded, captured again and shredded again after the set was taken: the second receipt
names a key that the set does not hold, although the key it does hold was destroyed.

When the same report names a key store or the queue file as unreadable or empty, deal with that
first and leave `NOVAFABRIC_HOME` as it is: the step then gives no other advice, because naming
another home would leave that file unread. The next restore says what the receipts need.

**The restored home may then still hold the erased keys. Do not use it.** If the home was moved,
set `NOVAFABRIC_HOME` to the home the deployment uses now and run the same restore again with
`--force`. Where that is not possible, copy the receipts from
`evidence/erasure/` of the home that ran the sweep, and from no other home, into
`evidence/erasure/` of the restored home, then run the same restore again with `--force`. Restore
keeps receipts that are already there. A receipt that you copy there is trusted like one from the
set, so check that it names the capsules of the failed records. When two shreds have a receipt of
the same file name, find each record in the audit log by its id, and copy the file from the home
that its `erasure_receipt_ref` names, or that home's new location. A record with reason
`receipt_not_written` may have no file to copy: the `dek.db` of the home that ran the sweep holds the
receipt until a later sweep has written it, so `NOVAFABRIC_HOME` must name that home. Where no copy
of a receipt is left in either place, nothing proves which key was destroyed: delete the restored
home.

When the step says that `the erasure receipt that they name can be read but does not prove the
shred of their capsule`, that receipt does not list the capsule, or it is named after a shred
record that the logs do not connect to the record. Read the subject that it names. If that is the
subject of those capsules, run `nova pii erase <subject> --retention-months 0` with
`NOVAFABRIC_HOME` set to the restored home before anything reads it.

**Receipts are not signed, and the checks above do not prove that one is genuine.** Anyone who can
write into the present home, and can read a key store or a set, can put a receipt there that
passes them. The replay then destroys the key that this receipt names in the restored home, and
reports the record as replayed, while the key that was really shredded stays. Restore with
`NOVAFABRIC_HOME` naming only a home that no one else can write to. If you cannot trust the
receipts there, put receipts that you trust into `evidence/erasure/` of the restored home before
you run the restore: a file there is read, and the present home's file of that name is not.

**The replay destroys only what the log records, so keep one audit log per deployment.**
`NOVAFABRIC_HOME` does not move the log: two homes of one user write to the same file unless
`NOVAFABRIC_AUDIT_LOG_PATH` separates them. A log that two deployments share, one merged from both,
or one that lost entries can lack the record of a shred. When no other record of that shred is left
in it, the restore exits 0 and the key comes back. A record that is left, one that says a sweep
found the key already gone, can be taken for a record of another deployment's shred of the same
capsule name. Then the restore also exits 0 while the key stays:

- The record is that of a later sweep, and the receipt read for it is the other deployment's: that
  deployment is installed at the same path, or its receipt was copied into the restored home, or
  `NOVAFABRIC_HOME` names it and the restored key store holds the key that the receipt names (a
  `dek.db` copied from one deployment to the other).
- The record is that of a further capsule of the same sweep, and the restored key store holds the
  key that the other deployment's receipt names (a `dek.db` copied from one deployment to the
  other).

One deployment alone can meet this too: a subject is shredded, captured again (which makes a new
key), backed up and shredded a second time, and the log loses the record of the second shred. If a
later sweep records a capsule of that shred as `already_shredded`, the restore fails and keeps the
key ([A key that cannot be told from a newer one](#a-key-that-cannot-be-told-from-a-newer-one)).
The second key still comes back, and the restore exits 0, when no such record is left, or when a
receipt of the first shred is at the logged path outside the home being restored and is taken to be
current (an earlier restore copied it back there, or the second shred could not write its receipt
under the capsule's name). The receipt of a shred lists every capsule of the subject that was due
with it, so a later sweep records `already_shredded` for each of them. A receipt written by v0.122.0 or
earlier lists the first capsule only: for the others, a later sweep records `no_dek` when the manifest
names the subject by id (`metadata.pii_subject_id`), and `skipped` when it names it by HMAC. Neither
record shows the restore anything: where the log holds no other record of the lost shred, the restore
exits 0 and the key comes back. Where a log may have lost entries, check the subject with
`nova pii erase` again after the restore.

The restore cannot detect these cases.

### A shred that is not on record yet

**Status: experimental**, like the crypto-shred itself.

A sweep writes a note into `dek.db` in the same step that deletes a key, and drops it when the
receipt and the audit entry are written. `nova pii erase`, the REST erasure routes and the erasure
queue write such a note too, and drop it when the audit entry is written. A note that is still there
means that the sweep or erasure was cut off or could not write one of them. The next erasure, or the
next `nova retention apply`, writes the missing audit entry of an erasure. `nova restore` reads the notes of the home being restored, of the
`dek.db` files that earlier `--force` restores moved aside there (`.pre-restore-*/`), and of the home
that `NOVAFABRIC_HOME` names:

- Every note destroys again the keys with the fingerprints in it, and no other, also when its shred is
  logged and another file is at the logged receipt path. A legal hold stops this like any other
  destruction.
- A logged record whose receipt is missing takes it from the note of the same record id.
- The notes are kept in the restored `dek.db`, so the next `nova retention apply` there records them.
  From the present home only those for a record or a key of the restored data are taken.

**The step fails when a `dek.db` among these cannot be read** and the restored key store holds a
key: `<file> cannot be read ... a destroyed key may be back`. That covers a file without read
permission, a store that another process holds locked, a corrupt or empty (0-byte) store, a path
that is not a regular file, a link anywhere in the path that does not resolve (storage not mounted),
a directory above it that cannot be searched, and a home that cannot be listed (its
`.pre-restore-*/` stores cannot be found). Such a file may hold the only proof of a shred. What the
logs and the other stores prove is replayed all the same. When the restored home holds no key, the
file is only named.

The same applies to the other files that the replay reads. The restore fails when an audit log (the
current one, or one under `.pre-restore-*/external/audit/`) or the erasure queue `erasure.db`
cannot be read, or is behind a link that does not resolve. For a `local-full` or `pg-dump` set, a
log that cannot be read before the restore starts is refused with nothing changed; a
`manifest-only` restore reports it as a failed step, after the files are restored. A restore of any
set is refused with nothing changed when the home being restored or the home `NOVAFABRIC_HOME`
names cannot be listed, or is behind a link that does not resolve. Any other error during the replay
is a failed step in the report, after the files are restored.

**An error while files are moved aside or written** (a full disk, say) also ends in a report, or for
a refused member in an error message, that says not to use the home. The legal holds are put back
and the shreds are replayed as far as that can be done; none of it counts as proof, and a file that
was half written is removed. Fix what the error names and restore into the same home with `--force`.

**An empty `erasure.db`** (0 bytes, or a database with no queue table, which is what a set made from
an empty file holds) has nothing to read and no access to fix. Put a copy of the file from that home
in its place. If there is none, rename it, with any `-wal` and `-shm` file beside it (keep them), run
the command that the report prints below the failed step to make an empty queue there, and restore again with
`--force`. An erasure since the set was taken whose audit entry was never written cannot be found
that way: check your own records of erasure requests.

**A restore of a `pg-dump` set that fails at `pg-restore`** stops there, after the files of the set
are in the home. The report then has a failed `crypto-shred-replay` step that says the replay did
not run: the home may hold a destroyed key. Fix what `pg-restore` says and restore into the same home
again with `--force`. A missing `pg_restore` is refused before anything is written.

**Do not change `NOVAFABRIC_HOME` or `NOVAFABRIC_AUDIT_LOG_PATH` to get past such a failure.** A
restore that names another home can pass without reading this one, and leave the destroyed key in
place.

1. **Do not use the restored home.** Fix the access (permissions, mount the storage) or stop the
   process that holds the file, then run the same restore again with `--force`.
2. If a file cannot be recovered, take every subject that was shredded from your own records and run
   `nova pii erase <subject> --retention-months 0` with `NOVAFABRIC_HOME` set to the restored home.
3. Then, as a decision of yours, move that file aside under another name (for example
   `dek.db.unrecovered`) and restore again. The file holds keys and subject names: keep it as
   protected as `dek.db`, or delete it.

A volume that is not mounted and leaves an **empty directory** behind looks like a home without a
key store: nothing is named and nothing fails. Check that `NOVAFABRIC_HOME` shows its files before
you restore.

The step also fails when one note cannot be read and the restored key store holds a key: `note(s) of
a shred that is not on record cannot be read`. Take the subject from your own records, run `nova pii
erase <subject> --retention-months 0` with `NOVAFABRIC_HOME` set to the restored home, then delete
the row from table `unrecorded_erasures` of each file the step names. The note lives only in those
files, so a lost home loses it.

### A key that cannot be read

**Status: experimental**, like the crypto-shred itself.

`nova restore` fails the `crypto-shred-replay` or the `erasure-record-check` step with `<n> key(s) in the DEK
store cannot be read, and may be erased ones`. A row of the table `data_subject_deks` in the restored `dek.db`
is damaged: its subject, or its key, is not UTF-8 text. The erased keys of all other subjects are destroyed
again; the damaged row is left as it is, because nothing shows whose key it is, or which.

**Do not use the restored home yet, and do not delete the row.** Without its key, the encrypted text of its subject
can never be read again. Another backup set in which the row is whole is the simplest way out. Otherwise look at the
row with [`nova pii dek-rows`](../cli-reference.md#nova-pii-dek-rows) (experimental), with `NOVAFABRIC_HOME` set to the
restored home and `NOVA_PII_PEPPER` to your pepper. It never prints a key, and it changes nothing without `--confirm`:

1. **Find it.** `nova pii dek-rows list` prints each row that cannot be read: its id, the damaged columns, and whether an
   erasure of its key is on record. `--show-subjects` adds the stored name; the text of a damaged name usually still shows
   whose it is.
2. **The name is damaged, and you know the subject** (the value of `--pii-subject`):
   `nova pii dek-rows repair <row-id> --subject '<subject>'`, then again with `--confirm`.
   With `NOVA_PII_PEPPER` set, `nova pii status <run>` for a capsule of that subject then says `active`. If the command says
   that the subject has another key already, the subject was captured again: go to step 5.
3. **The key is damaged:** `nova pii dek-rows repair <row-id> --from-db '<other dek.db>' --confirm` takes it from the
   `dek.db` of another set or home, from the row of the same subject and creation time. A row with another time holds another
   key. The same option repairs a damaged name from the row with the same key.
4. **Let the restore check the repaired row:** `nova backup create --home <restored home> -o repaired.tar.gz`, then
   `nova restore repaired.tar.gz --home <new home> --force`, with the same audit log. If the key is an erased one, this
   destroys it; if its subject is live, it stays. **Use the new home when this restore exits 0** and the damaged row was the
   only problem that the first restore named. An erasure logged without a key fingerprint is compared with the first set
   only.
5. **The row cannot be repaired.** Find out whether its subject was ever erased. Look in the restored home, in the home that
   was in use last, and in the audit log:
   - the receipts in `evidence/erasure/` name the subject;
   - `nova pii erasure-queue list` shows the start of `printf %s '<subject>' | sha256sum`;
   - `nova pii erase` leaves no receipt there, only the one that it printed or wrote to `--output`, and an `erasure.request`
     entry in the audit log. Its `subject_ref` is the subject's HMAC, as `subject_id_hmac` in the `redaction_manifest.json`
     of the subject's capsules, and is empty when `NOVA_PII_PEPPER` was not set: such an entry can be of any subject.

   Then:
   - **Never erased (a live subject):** keep the row. The restored home may be used if the damaged row is the only problem
     that the restore named. The text encrypted with that key cannot be read, and a restore of any set with this row fails
     the same way, so make the same check again.
   - **Erased, and the row is no newer than the erasure:** the key must not come back. Only then
     [delete the row for good](#delete-the-row-of-an-erased-key), and go to step 4.
   - **You cannot tell:** do not use the home, and do not delete the row.

`nova pii status` says `unknown`, not `erased`, for a subject without a readable key while there is a damaged row. After the
row is removed it still says `unknown` as long as the store holds keys and none of them is of a subject of that capsule,
because the pepper could be the wrong one. It says `erased` when another subject of the capsule has a key, or when no key is
left. **After a removal, `erased` means only that there is no key in this store**: see below.

While the subject, the tenant or the creation time of a row cannot be read, `nova retention apply` records every
`crypto-shred` of a capsule that names a subject as `error` and exits 1, because the row may be the key of that subject.
`nova retention plan` and `apply --dry-run` say so on stderr, and exit 0.

**`nova pii erase` says `<n> other key(s) in dek.db have a subject that cannot be read`** when it destroyed the subject's key
and such rows stay. The subject may have been captured again with `--pii-subject` after their first key was damaged. The REST answers, the
receipt and the `erasure.request` audit entry have the number as `unreadable_keys`. Find out whose the rows are (steps 1
and 5). A row that is known to be of the erased subject, and is no newer than the erasure, is an erased key:
[delete it for good](#delete-the-row-of-an-erased-key). Keep any other.

#### Delete the row of an erased key

Only for a row that is known to be an erased key. Stop everything that uses the home: `nova serve`, `nova server`, captures
and scheduled commands. Then:

```bash
nova pii dek-rows remove <row-id>              # says what it would do, and why it would refuse
nova pii dek-rows remove <row-id> --confirm
```

The command refuses under a legal hold, the `legal_hold` of a retention binding or a WORM lock (exit 3), and inside the
retention window, [counted as `nova pii erase` counts it](../cli-reference.md#pii-erase-window) (pass
`--retention-months 0` when the erasure was made without one). A row for which no erasure is on
record needs `--no-erasure-record`: the audit log may be missing, begin after the key was made or not have the erasure, or
`NOVA_PII_PEPPER` may not be set. If such a row also shows no subject, it needs `--owner-unknown` as well. Give these only
after step 5 above.

For a key that can still be read, only a record that names that key counts, so such a row can need
`--no-erasure-record` although its subject was erased. A **damaged** key cannot be compared: the default audit log is shared
by every home of a user, and with the same `NOVA_PII_PEPPER` an erasure of this subject in **another** home reads as `yes`
here, with no `--no-erasure-record` asked. Before you remove such a row, check that the erasure was made in this home.

It rewrites `dek.db` without its free space, where an older copy of the key can be, removes the row and writes a
`dek_row.remove` audit entry. If another program is using the file, the key is kept and the error says so.

**Then delete the copy.** The command keeps the row as it was in `<home>/dek-row-backups/`, and that file holds the key. The
removal is not an erasure by NovaFabric: it leaves no erasure receipt. A later `nova pii erase` of the subject deletes a copy
that names the subject, and says when a file there may still hold its key (`key_copies_may_remain`); a `nova retention apply`
that knows the subject only by its HMAC does not find a removed row. The key can still be in every backup set, in a disk
snapshot, and in any copy of `dek.db` that you made: destroy the copies, and let the sets expire or destroy them. A restore of
such a set brings the damaged row back. Once every copy is gone, neither the key nor the text encrypted under it can ever be
recovered.

### An erasure request that cannot be read

**Status: experimental**, like the erasure queue itself.

A row of the table `erasure_requests` in `erasure.db` is damaged: a column is not the text that a queue writes, the subject
does not match its hash, a `COMPLETED` request has no receipt that matches its hash, or a request in another state has the
receipt of a completed erasure. Nothing shows the state of
such a request, so it is `UNKNOWN`: it may be a completed erasure.

- `nova pii erasure-queue list` and the status route show it as `UNKNOWN`, next to the others.
- **A new erasure request works for every subject that has a key.** For a subject without one it ends `FAILED`, not
  `COMPLETED`, while a damaged row may be the proof that their key was erased. A subject whose own older request can be read
  is not affected.
- `nova restore` fails the `erasure-record-check` step with `<n> request(s) in the erasure queue cannot be read` when the
  restored store has a key that the row may be about.

**Do not use a restored home yet when that step fails, and do not delete the row**: it may be the only record of an
erasure. With nothing running on the home, and after a copy of the file:

1. **Find it.** `SELECT rowid, request_id, subject_sha256, hex(subject_id), hex(state), hex(requested_at) FROM
   erasure_requests;` The hex text of a damaged value usually still shows what it was. `subject_sha256` is `printf %s
   '<subject>' | sha256sum`.
2. **Find out what became of the request.** `evidence/erasure/<request_id>.receipt.json`, in this home or in the one that
   was in use last, is the receipt of a completed erasure and names its subject, or, for a repeat, the first request; a file
   that ends in `.deferred.receipt.json` or `.held.receipt.json` says that no key was destroyed. The audit log has an `erasure.request` entry whose `resource_id`
   is the request id, with its state.
3. **Another copy of `erasure.db` has the row whole:** replace the damaged one.
   `ATTACH '<other erasure.db>' AS o;` then `REPLACE INTO erasure_requests SELECT * FROM o.erasure_requests WHERE request_id =
   '<request id>';` If the request id itself is damaged, this adds the whole row beside the damaged one, which stays
   `UNKNOWN`. After a failed restore, let the restore check the repaired row, as in step 4 of
   [A key that cannot be read](#a-key-that-cannot-be-read).
4. **No whole copy, and the request was completed:** compare the key of its subject in the restored `dek.db`
   (`SELECT created_at FROM data_subject_deks WHERE subject_id = '<subject>';`) with `erased_at` in the receipt. A key that is
   older than the erasure is the erased one: run `nova pii erase` for the subject, with `NOVAFABRIC_HOME` set to the
   restored home. A newer key belongs to a later capture: keep it.
5. **You cannot tell whose request it was, or whether it was completed:** do not use the restored home. A set that was
   taken after the last erasure brings no erased key back.

After step 4 the home may be used if the damaged row was the only problem that the restore named. The row stays, so a
restore of a set that has it can fail the same way: make the same check again.

### Decision log chain breaks

**Status: works today** (the refusal). There is no override flag; one is
**future design**, deferred until an ADR decides it.

`nova restore` replays crypto-shreds and logged erasures only from a decision
log whose hash chain verifies, and it checks every decision log it reads,
whether or not that log holds a shred record:

- the deployment audit log: `NOVAFABRIC_AUDIT_LOG_PATH`, else
  `$XDG_DATA_HOME/novafabric/audit.jsonl`, else
  `~/.local/share/novafabric/audit.jsonl`. When the set carries an audit log,
  the restore first writes it into that path's directory as `audit.jsonl`, so
  with a path named `audit.jsonl` (both defaults are) this is the log from the
  backup;
- the live audit log that this and every earlier `--force` restore into the home
  moved aside (`<home>/.pre-restore-*/external/audit/audit.jsonl`). That is the
  only record of an erasure made after the backup;
- the logs moved aside in the same way in the home `NOVAFABRIC_HOME` names. So a
  broken log there stops the replay of a restore into **any** home.

One broken line anywhere in any of these logs fails the `crypto-shred-replay` step.
That step runs **after** extraction: the set's files are already in the home,
and what was there before was moved aside into `.pre-restore-…/`, not deleted.
The restore reports FAILED and exits 1, and the restored deployment must not
serve reads. The step names each broken log, its first broken line and the
reason, for example:

```text
crypto-shred-replay: decision log hash chain does not verify:
  /srv/nova/audit.jsonl: first broken line 4812: prev_hash mismatch (3 chain error(s)). …
```

**Causes.** The chain cannot tell these apart, which is why it refuses:

- **Two processes appending at once, in a release before v0.107.0.** The audit
  log had no file lock then, so two writers could chain onto the same
  predecessor (`prev_hash mismatch` on the later line). The fork stays in the
  log for good; a log that was written by several processes before v0.107.0
  may carry one.
- **A torn line.** A crash in the middle of a write leaves a partial line
  (`invalid JSON`). The next entry starts on a new line, so the torn line can
  sit anywhere in the log, not only at its end.
- **A line NovaFabric's audit writer did not write**: a hand edit, a line
  appended by another tool, a log cut short or two logs joined (`entry_hash
  mismatch`, `prev_hash mismatch`, `not a JSON object`, `not valid UTF-8`).
- **Deliberate tampering**, which looks the same as any of the above. The chain
  is unkeyed: it catches an edited line, not a writer who recomputes the whole
  chain.

**What you can do today.**

- **Do not repair the log in place.** Rewriting the chain so that it verifies is
  exactly what the check exists to catch, and it would destroy the evidence of
  what happened. Keep a copy of the broken log.
- **The only workaround** is to run the restore with `NOVAFABRIC_AUDIT_LOG_PATH`
  pointing at a file that does not exist, in an empty directory, set for that
  command only:

  ```bash
  NOVAFABRIC_AUDIT_LOG_PATH=/srv/restore-tmp/no-replay.jsonl nova restore set.tar.gz --home /srv/nova
  ```

  **This skips the crypto-shred replay entirely.** No shred and no logged
  erasure is re-applied (one recorded in the erasure queue still fails the restore when its key
  is back), so a key destroyed after the backup was taken comes
  back from the backup, and the data it protected is readable again. Use it only
  when you have established that no crypto-shred or erasure happened after the
  backup was taken, or when you will re-apply each one by hand afterwards
  (`nova pii erase` for erasures; see the erasure paragraph above). If the set
  carries an audit log, the restore writes it into that directory as
  `audit.jsonl`: name the variable's file anything else, or the restored log is
  the one checked and the step fails again. A broken log under `.pre-restore-*/`
  is still checked. In the home being restored, restore into an empty `--home`,
  or move that directory out of the home (keep it) for this run; in the home
  `NOVAFABRIC_HOME` names, only moving it out helps.

