# Operator playbook: install, verify, back up, upgrade, recover

> **Written for NovaFabric v0.110.0** (tag `v0.110.0`, commit `a41bc49b`, released 2026-12-04).
> On 2026-12-07 the published v0.110.0 wheel, sdist, image and chart were checked as in §2. The wheel
> was installed with no extras into a clean Python 3.12 environment, and the local-mode checklists in
> §4 to §6 were run end to end against it in a throwaway home. Every `nova` command in this page's
> checklists, and its flags, resolves in that build. Commands that were not run say so where they
> appear. The Compose steps in §3a were checked against the scripts' source and `--help`, not run
> against a live Docker host.
> Only the latest release is supported before v1.0 ([support policy](../support-policy.md)). If you
> run a different version, read the release notes in [`docs/releases/`](../releases/) for every
> version between yours and the one on this page before you follow it.

This page puts the operator's job in order, as numbered checklists. Install, check the install, check
the release artifacts, back up, restore, upgrade, roll back, and recover from the most common failures.
It links to the detailed pages and does not copy them. When this page and a detailed page disagree,
the detailed page wins, and the disagreement is a bug in this page.

**Maturity labels** follow the [docs honesty rule](../../CONTRIBUTING.md#documentation-status-labels):
**works today** · **experimental** (implemented, interfaces may change) · **planned** (on the
[roadmap](../../ROADMAP.md) with a target) · **future design** (intent only). A label applies to a
NovaFabric feature. Third-party tools (`pip`, `cosign`, `gh`, `helm`, `pg_dump`) carry no NovaFabric
label; instead, each step says whether it was run for this page.

## 0. Find the version you have

| Where it runs | Command | What you see on v0.110.0 |
|---|---|---|
| CLI (pip, uv, pipx) | `nova --version` | `novafabric 0.110.0` |
| Python environment | `python -m pip show novafabric` | `Version: 0.110.0` |
| Container image | `docker run --rm --entrypoint nova ghcr.io/mskazemi/novafabric:0.110.0 --version` | `novafabric 0.110.0` (the image's own entrypoint waits for Postgres, so override it) |
| Container image (no run) | `docker image inspect <image> --format '{{index .Config.Labels "org.opencontainers.image.version"}}'` | `0.110.0` |
| Helm release | `helm list` | `CHART` is `novafabric-<version>`. The chart's `appVersion` is the image tag it deploys unless `image.tag` is set |
| Running server | `GET /v0/version` with a `reader` token ([monitoring](monitoring.md) §3) | structured build identity |

The publish workflows derive the chart version, the chart's `appVersion` and the image tag from the
git tag (`publish-chart.yml` packages with `--version` and `--app-version` taken from the tag). The
PyPI version comes from `pyproject.toml`, which the [release process](../release-process.md) sets to
the same number before tagging. So one number names all four for a given release.

---

## 1. Pick your path

| Target | Install guide | Maturity |
|---|---|---|
| Laptop, CI job, researcher (CLI only) | [Installation](../installation.md) "Light" + [Getting Started](../getting-started.md) Step 1 | **works today** |
| Local dashboard | [Installation](../installation.md) "Desktop" + [Dashboard](../dashboard.md) | core **works today**, dashboard **experimental** |
| Shared server on one host (Postgres) | [Server deployment](server-deployment.md) Scenario 2, then Scenarios 3/4 for auth | **experimental** |
| Container / Compose | [Server deployment](server-deployment.md) Scenario 6. From v0.110.0 the source-tree compose file requires real secrets and comes with a preflight and a versioned bundle (§3a). Earlier releases hardcoded demo passwords | **experimental** |
| Kubernetes (Helm) | [Helm chart README](../../deploy/helm/novafabric/README.md) + [Server deployment](server-deployment.md) Scenario 5 | **experimental** |
| Single host under systemd (Ansible) | [Ansible role](../../deploy/ansible/README.md) + [Server deployment](server-deployment.md) Scenario 7 | **experimental** |
| Air-gapped site | [Air-gapped install](air-gapped-install.md) §2 (wheel mirroring), a signed bundle with a complete wheelhouse and a standard-library offline verifier ([Air-gapped install](air-gapped-install.md) §8), and an offline check of a whole air-gap release directory ([Installation](../installation.md#air-gap-release-directory-experimental)) | wheel mirroring **works today**; the bundle and directory check **experimental** |
| HPC / SLURM / cluster capture | [Operator guide](../operator-guide.md) §3 + [Cluster-scale migration](cluster-scale-migration.md) | **experimental**, partial |

For every path side by side (OS, services, storage, auth, TLS, backup, upgrade, and what CI actually
runs for each one), see the [deployment matrix](deployment-matrix.md).

**Tested versions** ([support policy](../support-policy.md), **works today**):

- Python **3.12**. `requires-python` is `>=3.12`, and every job in `ci.yml` runs 3.12 only.
- PostgreSQL **16**, the service image the CI integration tier runs.
- Linux x86_64. The image is also built for arm64 but is not tested there.
- Kubernetes **1.37** for the Helm chart (**experimental**): the only version `helm-kind.yml` installs,
  upgrades and rolls back it on. That pin, and the upgrade from the newest published chart, landed
  after v0.110.0 was tagged, so v0.110.0 was released without them
  ([release notes](../releases/v0.110.0.md), "Known limits").

---

## 2. Check the release artifacts before you install them

What v0.110.0 publishes, and what each artifact carries:

| Artifact | Where | Integrity evidence | Check |
|---|---|---|---|
| Wheel + sdist | PyPI `novafabric` | SHA-256 digests on PyPI; GitHub artifact attestation (SLSA build provenance) signed by `publish-pypi.yml`; uploaded by Trusted Publishing (OIDC, no stored token) | 2a: **works today** (run for this page) |
| Wheel SBOM (CycloneDX) | artifact of the `publish-pypi.yml` run, not a release asset | none beyond the run itself. The step is `continue-on-error`, so a release can ship without one | download it from the Actions run |
| Container image (amd64, arm64) | `ghcr.io/mskazemi/novafabric:<X.Y.Z>` | keyless cosign signature (Fulcio + Rekor) on the digest; GitHub attestation (SLSA provenance); BuildKit SBOM + provenance; trivy report as a run artifact; a fixable CRITICAL finding on either platform stops the release before the image is tagged or signed (**experimental**, see [release process](../release-process.md)) | 2b: **works today** (run for this page) |
| Helm chart | `oci://ghcr.io/mskazemi/charts/novafabric` | v0.115.0 and earlier: **no signature or attestation of its own.** Its OCI digest, and (**experimental**) its `.tgz` SHA-256 in the signed release manifest. From v0.116.0 (**experimental**; the v0.116.0 chart is on GHCR, and no check of its signature is recorded yet): a keyless cosign signature and a GitHub attestation from `publish-chart.yml` on the OCI digest | 2c: **works today** (run for this page) |
| GitHub Release | `v<X.Y.Z>` on the repository | release notes, and (**experimental**) `release-manifest.json` and the Compose bundle, each with its Sigstore bundle, attached after publication by the release check `verify-release.yml` once every channel passes | [Release manifest](../release-manifest.md#signed-manifest-on-the-github-release-experimental) |

Values for **v0.110.0**, read from PyPI and GHCR on 2026-12-07:

| Item | Expected value |
|---|---|
| `novafabric-0.110.0-py3-none-any.whl` SHA-256 | `43d61f0f8daa90b6beb299722aae047f0a48d79b72a9a35f4266176dfb6d38a5` |
| `novafabric-0.110.0.tar.gz` SHA-256 | `eb5f09ceb7a3fa47bcfdba95c46793b26b64c0f829abb183f9f9414f332757b1` |
| Image digest for tag `0.110.0` | `sha256:d826b75997f61766d4bef3be011de5e9e073936a98edcfb7c86d8b3ff1235c0d` |
| Chart `0.110.0` OCI manifest digest | `sha256:3117bd0522617623977b47fbc78c4f1cc95faecaa521286817513462a0dcfdb1` |
| Chart `novafabric-0.110.0.tgz` SHA-256 | `a305a3701ef47eb5579fe949c11e9986af3859f9ef31f1b30f773046d6061978` |
| Signer of the wheel attestation | `https://github.com/MSKazemi/novafabric/.github/workflows/publish-pypi.yml@refs/tags/v0.110.0` |
| Signer of the image signature and attestation | `https://github.com/MSKazemi/novafabric/.github/workflows/release-image.yml@refs/tags/v0.110.0` |
| OIDC issuer (both) | `https://token.actions.githubusercontent.com` |

For another version, derive the same values from the same sources (the commands below print them).
Do not copy them from this page. **Experimental:** a signed, machine-readable release manifest that
carries the file hashes and the image digest is written after publication by the release check
`verify-release.yml`, which also checks every value in this table from a clean runner, and attached to
the GitHub Release. The signature on v0.110.0's manifest verified on 2026-12-07
([Release manifest](../release-manifest.md#signed-manifest-on-the-github-release-experimental)). The manifest
format (versions 1 and 2) is stable; the scripts and the release check that write, sign and check it are
experimental. **Experimental:**
`scripts/verify_airgap_release.py` checks a whole air-gap directory (artifacts, Compose bundle, image
archives) against such a manifest, offline
([Installation](../installation.md#air-gap-release-directory-experimental)). The manifest is unsigned,
so the check detects corruption and mix-ups, not a directory replaced together with its manifest.

### 2a. Python package

1. Download the exact version without installing it:

   ```bash
   V=0.110.0
   python -m pip download "novafabric==$V" --no-deps --only-binary=:all: -d nf-dl/
   ```

2. Compare its SHA-256 with the digest PyPI publishes:

   ```bash
   python -m pip hash nf-dl/novafabric-$V-py3-none-any.whl
   curl -s "https://pypi.org/pypi/novafabric/$V/json" | python3 -c \
     'import json,sys; [print(u["filename"], u["digests"]["sha256"], "YANKED" if u["yanked"] else "") for u in json.load(sys.stdin)["urls"]]'
   ```

   The two digests must match, and no file may say `YANKED`.

3. Check the build provenance, pinned to the publishing workflow and the tag:

   ```bash
   gh attestation verify nf-dl/novafabric-$V-py3-none-any.whl \
     --repo MSKazemi/novafabric \
     --signer-workflow MSKazemi/novafabric/.github/workflows/publish-pypi.yml \
     --source-ref "refs/tags/v$V"
   ```

   Exit status 0 means the attestation verified. Add `--format json` to see the certificate. The same
   attestation also covers the sdist. With `--signer-workflow` set to another workflow, the check
   fails (exit 1), so the pin is doing work.

4. Install the file you checked, not a fresh download: `python -m pip install nf-dl/novafabric-$V-py3-none-any.whl`.
   This checks only the NovaFabric distribution. To hash-pin its dependencies as well, use a fully
   pinned requirements file with `--require-hashes`, or the offline wheel mirror in
   [Air-gapped install](air-gapped-install.md) §2.

PyPI also serves a PEP 740 provenance record for the v0.110.0 wheel, written by the PyPI upload action.
This project documents no check for it. Step 3 is the documented one.

### 2b. Container image

Use a cosign 3.x client. The release signs with cosign v3.0.6 (pinned in the image release workflow),
and the check below was run with that version.

The signing workflow depends on the release: `release-image.yml` for v0.110.0 and later (the example
below), `publish-image.yml` for v0.109.0 and earlier. Put the right file name in both the identity and
`--signer-workflow`.

1. Check the signature with an exact identity, not a prefix match:

   ```bash
   V=0.110.0
   cosign verify "ghcr.io/mskazemi/novafabric:$V" \
     --certificate-identity "https://github.com/MSKazemi/novafabric/.github/workflows/release-image.yml@refs/tags/v$V" \
     --certificate-oidc-issuer https://token.actions.githubusercontent.com
   ```

   cosign prints the claims it checked and a JSON payload whose `docker-manifest-digest` is the image
   digest. [Server deployment](server-deployment.md) uses the same exact tag-ref identity.

2. Check the build provenance:

   ```bash
   gh attestation verify "oci://ghcr.io/mskazemi/novafabric:$V" \
     --repo MSKazemi/novafabric \
     --signer-workflow MSKazemi/novafabric/.github/workflows/release-image.yml \
     --source-ref "refs/tags/v$V"
   ```

3. Deploy by digest, not by tag. Tags such as `0.110.0`, `0.110` and `latest` can be moved; a digest
   cannot. Example: `ghcr.io/mskazemi/novafabric@sha256:d826b75997f61766d4bef3be011de5e9e073936a98edcfb7c86d8b3ff1235c0d`.

Docker Hub is an optional mirror that is pushed only when the repository has a Docker Hub token
configured. The signature and attestation above are made for the GHCR reference.

### 2c. Helm chart

The chart of v0.115.0 and earlier is not signed and has no attestation of its own. Pin its OCI
digest, and check the file against the signed release manifest (**experimental**). From v0.116.0,
`publish-chart.yml` also signs the digest and attests its provenance (**experimental**: no release
has run it yet, so the commands are in
[Release manifest](../release-manifest.md#signed-helm-chart-experimental), not recorded as run
here). Steps 1 to 3 were run for this page with Helm v3.22.1; step 4 was not.

1. `helm pull oci://ghcr.io/mskazemi/charts/novafabric --version 0.110.0` prints a `Digest:` line.
   Compare it with the expected chart digest.
2. `sha256sum novafabric-0.110.0.tgz` must equal the `helm-chart` entry in `release-manifest.json`,
   after you have verified that file's signature
   ([Release manifest](../release-manifest.md#signed-manifest-on-the-github-release-experimental)).
3. `helm show chart novafabric-0.110.0.tgz`. `version` and `appVersion` must both be `0.110.0`.
4. Install from the file you checked (`helm install nova ./novafabric-0.110.0.tgz …`) and set
   `image.repository` + `image.tag`, or your registry's digest form, to the image you verified in 2b.

### 2d. If a release is broken

What exists:

- **works today:** a tag whose CI is not green on that exact commit publishes nothing to any channel
  (the `ci-green` job in each publish workflow; [release process](../release-process.md) §7).
- **experimental:** the daily release check `verify-release.yml` fails when a channel of the latest
  release is missing or wrong (no PyPI file, no image tag, no chart, a failed signature or
  attestation, a file that no longer matches the attached manifest). The scheduled-run alert turns
  the failure into an issue, "Scheduled workflow failing: Verify published release". It detects; it
  does not repair. The recovery paths are in [release process](../release-process.md) §9.
- PyPI marks a yanked file. Step 2a.2 prints `YANKED` for it, and the release check fails on it.
- The fix for a broken release is a new release. Only the latest tag is supported, and earlier tags
  get no fixes ([support policy](../support-policy.md)).

---

## 3. Install

1. Choose the path in §1 and follow its install guide.
2. Pin the version on every channel:
   - pip: `python -m pip install "novafabric==0.110.0"`. Add only the extras you use, for example
     `'novafabric[server]==0.110.0'`; [Installation](../installation.md) lists them.
   - image: the digest you verified in §2b.
   - chart: `--version 0.110.0`, or the `.tgz` you verified in §2c.
3. Server, container and Helm paths: provision Postgres, TLS, auth and secrets yourself. Neither the
   package nor the chart does this for production. The chart's bundled Postgres is for evaluation only
   ([Helm README](../../deploy/helm/novafabric/README.md)).
4. Do not expose `nova serve` (the dashboard) beyond loopback as a substitute for a server. It is not
   read-only ([Installation](../installation.md), "Desktop").

### 3a. Single-host Docker Compose (experimental)

These steps apply to a checkout of the v0.110.0 tag (or later). [Installation](../installation.md#docker-compose-stack-first-run) is the detailed page; this
is the order to run it in. Every script below is Python 3 standard library only. The steps were
checked against the scripts and the `Makefile`, not run against a live Docker host for this page.

| Step | Command (repository root) | Expected result |
|---|---|---|
| 1. Generate the secrets | `python3 scripts/compose_bootstrap.py` (or `make compose-bootstrap`) | `compose-bootstrap: generated NOVA_POSTGRES_PASSWORD` (and the ClickHouse and AGE ones); `deploy/docker/.env` is mode `0600`. Values are never printed, and a value already set is kept |
| 2. Check them | `python3 scripts/compose_bootstrap.py --check` | `compose-bootstrap: … is complete (mode 0600)`, exit 0. Exit 1 on a missing secret, a loose file mode or a leftover demo value |
| 3. Create the data directories | `DATA="${NOVA_DATA_DIR:-$HOME/novafabric-data}"; mkdir -p "$DATA/capsules" "$DATA/nova"` | both exist. Use the `NOVA_DATA_DIR` Compose will see: if you set it only in `deploy/docker/.env`, export the same value in this shell first |
| 3b. Hand them to the container user, when `id -u` is not `1000` | `sudo chown -R 1000:1000 "$DATA/capsules" "$DATA/nova"` | `ls -ln "$DATA"` shows owner `1000` on both. The container runs as uid 1000 (`deploy/docker/Dockerfile`); without this it cannot write its token and step 5 times out |
| 4. Preflight, read-only | `python3 scripts/compose_preflight.py` (or `make compose-preflight`; add `--profile prod` for `make prod-up`) | one PASS / WARN / FAIL / SKIP line per check; exit 0 when nothing FAILs. Each FAIL carries a `fix:` line |
| 5. Start | `make dev-up` | builds the image from the checkout, starts `postgres` and `nova`, waits for the dashboard token, then prints the dashboard URL and, separately, the session token. Paste the token into the connect form and treat it as a secret |
| 6. Check it | `docker compose -f deploy/docker/docker-compose.yml ps` | `postgres` and `nova` both report `healthy` |
| 7. Probe liveness | `curl -fsS http://127.0.0.1:4321/livez` | `{"status":"ok"}`. The port is bound to `127.0.0.1` only |

`make dev-up` builds the image from the source tree, so the image you run is not the signed one in §2b.
To run the signed image instead, build the versioned Compose release bundle from its digest
([Installation](../installation.md#compose-release-bundle-experimental)), or download it from a
GitHub Release (v0.110.0 is the first to carry it, signed). Its `README.md` carries its own verify, install, upgrade and rollback steps, and
`python3 scripts/compose_preflight.py --compose-file <bundle>/compose.yaml` checks an unpacked bundle.

**Back up and upgrade the source-tree stack.** Dump PostgreSQL first:
`docker compose -f deploy/docker/docker-compose.yml exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" --format=custom "$POSTGRES_DB"' > pre-upgrade.dump`.
Then check out the new version, run steps 1, 2 and 4 again, and `make dev-up`. Step 1 keeps the
secrets you have and adds any the new version requires: 0.113.0 requires `NOVA_NATS_PASSWORD` for
every profile. If you run the `prod` profile, back up the `nats-data` volume before you check out
0.113.0 ([Upgrade guide](upgrade-guide.md#v01130--nats-credentials-and-other-breaking-changes)). The
`nova` container migrates the database when it starts. Never use `docker compose down -v`, which deletes the volumes.
A stack created before the secrets change still expects the old demo passwords. Follow
[Installation](../installation.md#upgrading-a-stack-created-before-this-change) before step 1.

**Roll back.** There is no schema downgrade (§8). Older code may not start on a database a newer
release migrated: v0.109.0 does not start on a v0.110.0 schema. The release bundle's `README.md`
("Roll back") gives the restore commands, tested for an upgrade from v0.109.0 to v0.110.0 and back.
They work for this stack too with `-f deploy/docker/docker-compose.yml` added: keep the current
database in a dump, remove the `pg-data` volume (`docker volume ls` shows its full name, which
depends on the project name), start only `postgres`, re-create the `novafabric_app` and
`novafabric_migrator` roles, and `pg_restore` `pre-upgrade.dump` in a single transaction.

---

## 4. Check the install

**Status: works today** (the seal steps are **experimental**: NovaSeal is opt-in).

Run the smoke test in a throwaway home, so it touches neither your real capsules nor your real audit
log. `NOVAFABRIC_AUDIT_LOG_PATH` matters: the audit log location does not follow `NOVAFABRIC_HOME`.

1. Check the CLI and the environment:

   ```bash
   nova --version                 # novafabric 0.110.0
   nova doctor                    # exit 0
   nova doctor --check-extras     # lists each extra as complete or incomplete, with the install command
   ```

2. Capture, check and verify one run in an isolated home:

   ```bash
   T=$(mktemp -d)
   (
     set -e
     unset NOVAFABRIC_CAPSULE_DIR
     export HOME="$T" XDG_CONFIG_HOME="$T/.config" XDG_DATA_HOME="$T/.local/share" \
            NOVAFABRIC_HOME="$T/nf" NOVAFABRIC_AUDIT_LOG_PATH="$T/audit.jsonl"
     nova seal init                                        # local signing key + local CA, offline
     nova capture python3 -c "print('hello from nova')"    # exits with the workload's exit code
     RUN="$NOVAFABRIC_HOME/capsules/$(ls "$NOVAFABRIC_HOME/capsules" | tail -1)"
     nova validate "$RUN"                                   # ✓ Valid capsule: <run-id>  status=success
     nova verify "$RUN"                                     # signature_ok=True … identity_trust=self-asserted
     nova verify --ca-bundle "$NOVAFABRIC_HOME/keys/novaseal/ca.crt.pem" "$RUN"   # … ca_chain_ok=True, identity_trust=local-ca-pinned
     nova seal log verify                                   # Consistency: OK
   )
   ```

   On v0.110.0 every command exits 0. `timestamp_ok=None` is expected: no timestamp authority is
   configured, so the seal carries no trusted time ([Getting Started](../getting-started.md), "Seal your
   captures"). If `python3` is not on `PATH`, the capture still writes a capsule, records
   `status=failure` and exit code 127, and exits 127.

3. Check storage: `nova doctor --check-storage`. A new home reports `Schema version  not initialised`
   and `Migrations  pending`, and suggests `nova db upgrade --track registry --backend sqlite`.
   - Local mode does not need that step: capture, validate, verify, backup and restore all ran on a
     home in this state.
   - `nova db upgrade` needs the `server` extra (it imports Alembic and SQLAlchemy). On a base install
     it exits 2 and says which extra to install. With `'novafabric[server]==0.110.0'` installed it
     succeeds, and the report then reads `Schema version  1` and `Migrations  up to date`.

4. Server, container and Helm paths: also probe `/livez` and `/readyz`, and call `/v0/version` with a
   token ([monitoring](monitoring.md); [Helm README](../../deploy/helm/novafabric/README.md) shows how
   to read the pod's local token).

5. Remove the throwaway home: `rm -rf "$T"`.

---

## 5. Back up

The authoritative procedure is the [Backup & restore runbook](backup-restore.md). Back up before
every upgrade.

**Local mode. `nova backup create` / `nova backup verify` are experimental, and the run below was done
for this page.**

1. Create a backup set (registry snapshot via SQLite's online-backup API, capsules, state stores,
   redacted config, a manifest that is DSSE-signed when a local NovaSeal profile exists):

   ```bash
   nova backup create -o novafabric-$(date +%F).tar.gz
   ```

   The output lists a coverage row for every store. `keys: excluded` is the default. Signing keys are
   backed up separately ([NovaSeal key management](../novaseal-key-management.md)).
2. Check it offline: `nova backup verify novafabric-<date>.tar.gz`. Expect `Members: N ok / N total`
   and `✓ Backup set verified`. Exit 1 on any mismatch.
3. Store the set encrypted, with restricted access. It contains `dek.db`, the per-subject data keys
   (runbook, "Custody note").

**Server mode (Postgres).** `pg_dump` **works today**. The verified set
(`nova backup create --profile pg -o <set>.tar.gz`, with the DSN in `NOVA_DSN`, never on the command
line) is **experimental** and was not run for this page. See runbook §1.2. Point-in-time recovery is
Postgres's job (WAL archiving or your provider's PITR).

---

## 6. Restore

**Local mode: `nova restore` is experimental, and the run below was done for this page. Postgres
restore: experimental, not run for this page.**

1. Restore into an empty home. A non-empty home is refused without `--force`, which moves the old data
   aside instead of deleting it:

   ```bash
   nova restore novafabric-<date>.tar.gz --home /path/to/empty-home
   ```

   It verifies the set first (you cannot skip this), extracts, migrates to head, replays crypto-shreds,
   and checks storage and the seal log. It prints `✓ Restore complete — verification chain passed` only
   when every step passes, and exits 1 otherwise.
2. Postgres: `nova restore <set>.tar.gz --dsn "$TARGET_DSN"` runs the whole sequence, including the
   migration to head. After the manual `pg_restore` fallback instead, run
   `nova db upgrade --track registry --backend postgres` yourself. A bare `nova db upgrade` migrates a
   different database (the MetadataStore tier). See runbook §1.2.
3. **A restore is not done until these pass** (runbook §1.5):

   ```bash
   nova doctor --check-storage
   nova seal log verify
   nova validate <restored-capsule-dir>
   nova verify <restored-capsule-dir>        # needs no private key; add --ca-bundle to pin the CA
   nova ledger verify <restored-capsule-dir> # only for capsules anchored with `nova ledger anchor`
   ```

   `nova ledger verify` exits **10** (`NO_CHECKPOINT`) on a capsule that was never anchored. That
   means there is no ledger to check, not that the restore failed.
4. Two things you may see after a restore:
   - `nova restore` recreates a capsule's missing `inputs/` and `outputs/` directories and says so
     (v0.110.0 and later). With the v0.109.0 binary, a restored capsule can fail `nova validate` with
     `missing directory: inputs`; upgrade, or recreate only that empty directory.
   - `nova doctor --check-storage` can still read `Migrations  pending` on the restored home, although
     `nova restore` reported the registry schema at head. `nova db upgrade --track registry --backend
     sqlite` (`server` extra) records it, and the report then reads `up to date`.
5. Rehearse it with the scripted single-host restore drill, `scripts/backup_restore_drill.py`: [Backup & Restore Runbook](backup-restore.md) §1.8. CI runs it on every
   change to the backup code, nightly, and once with the previous release making the set.

Moving capsules between instances, rather than restoring one: `nova export-blob` + `nova import`,
**experimental** (runbook §1.7).

---

## 7. Upgrade

The authoritative procedure is the [Upgrade guide](upgrade-guide.md). The contract is N → N+1 for one
minor at a time (**works today** as a release gate). Skipping minors is outside it.

1. Read the release notes for each version you will cross ([`docs/releases/`](../releases/), section
   "Behaviour changes and upgrade notes"). v0.110.0 needs action for Helm and Compose database
   passwords, moves the MetadataStore migration stamp, and makes some validation and compliance
   commands fail where they passed before ([v0.110.0 notes](../releases/v0.110.0.md)).
2. Back up and verify the set (§5).
3. Stop every writer: `nova serve`, `nova server`, running captures. Never run two writers against one
   database.
4. Install the new version, pinned and checked (§2, §3): `python -m pip install -U "novafabric==<new>"`.
5. Migrate the registry track: `nova db upgrade --track registry --backend postgres` (or
   `--backend sqlite`). Upgrade guide §4 explains why `--track registry` matters. The command needs the
   `server` extra (§4 step 3). If `NOVAFABRIC_METADATA_DSN` names the same Postgres database, run
   `nova db upgrade --backend postgres` (the MetadataStore track) first; each track keeps its own
   version table (upgrade guide §4b).
6. Start the writer again: `nova server start --backend postgres` (server mode) or
   `nova serve --experimental` (dashboard).
7. Re-run §4 against the real home, and `nova validate` a recent capsule.

Helm: `helm upgrade nova oci://ghcr.io/mskazemi/charts/novafabric --version <new>`, keeping
`replicaCount: 1`. The init container migrates on rollout. A release older than v0.102.0 refuses to
upgrade until you set `upgradeAcknowledged: true` ([Server deployment](server-deployment.md)
Scenario 5). From chart 0.110.0, the bundled Postgres also refuses until
`postgres.auth.password` is set to the password the database already has (`nova` for the old
default; [upgrade guide §6](upgrade-guide.md#6-version-specific-upgrade-notes)). Not run for this page.

> **Container and Helm server mode migrate both tracks** (works today, new in v0.110.0). The image
> entrypoint and the Helm init container run the MetadataStore track
> (`nova db upgrade --backend postgres`) and then the registry track
> (`nova db upgrade --track registry --backend postgres`) against the one database. Each track keeps
> its own version table, so the server's schema guard reads only the registry stamp. A database an
> earlier image or chart stamped `v005` is repaired on upgrade by a one-time stamp move; the move
> refuses an ambiguous state instead of guessing ([Upgrade guide](upgrade-guide.md) §4b).

---

## 8. Roll back

Supported ([Upgrade guide](upgrade-guide.md) §7):

1. **Code back by one minor, schema left as it is.** `python -m pip install "novafabric==<previous>"`,
   or `helm history nova` then `helm rollback nova <REVISION>` (Helm commands not run for this page).
   - The server's schema guard refuses older code on a schema it does not know (`E-SKEW-AHEAD`,
     `src/novafabric/server/schema_skew.py`). So if the release you are leaving added a registry
     migration, the older `nova server start` refuses to start. `NOVAFABRIC_ALLOW_SCHEMA_SKEW=1` is the
     documented break-glass. It is unsupported for normal operation; unset it after the incident.
   - A migration on the MetadataStore track rules it out too: the older `nova db upgrade`, which the
     image, the chart and the systemd unit run before the server, stops with `Can't locate revision`.
     The release after v0.122.0 adds one; the ways back are in
     [Upgrade guide §7](upgrade-guide.md#back-to-v01220-from-metadatastore-v006).
   - **v0.110.0 → v0.109.0:** no migration revision was added, but v0.110.0 moved the MetadataStore
     stamp to its own table (§7). A registry-only server installed with pip needs no SQL (not run for
     this page). The v0.109.0 image (any mode) and chart run the MetadataStore migration at start, so
     they need the pre-upgrade backup restored; this was checked for the Compose dashboard only. For
     the other cases, see [Upgrade guide §4b](upgrade-guide.md#4b-the-metadatastore-version-table-and-the-one-time-stamp-move).
2. **Anything further, or a failed migration:** reinstall the version that wrote the pre-upgrade
   backup, then restore the backup with it (§6): a newer `nova restore` may migrate the data again.

Not supported: schema downgrades (`alembic downgrade`), Postgres → SQLite, and downgrading capsules or
sealed evidence.

---

## 9. Recover from the common failures

First moves for any incident ([Incident runbook](incident-runbook.md)):
`nova doctor --check-storage`, then `nova support-bundle` (a secret-safe diagnostics tarball,
**experimental**).

| Symptom | First check | Where to go |
|---|---|---|
| `nova: command not found`, or the wrong version | `python -m pip show novafabric`; `which -a nova` | §0, §3 |
| A command says an extra is missing | `nova doctor --check-extras` (prints the install command) | [Installation](../installation.md) |
| `nova doctor --check-storage` says `Migrations pending` | `nova db upgrade --track registry --backend <sqlite\|postgres>` (needs the `server` extra; a new local home can stay as it is, §4 step 3) | [Upgrade guide](upgrade-guide.md) §4 |
| Server refuses to start with `E-SKEW-BEHIND` | schema behind the code: same command as above | [Upgrade guide](upgrade-guide.md) §4a |
| Server refuses with `E-SKEW-AHEAD` | old code on a newer schema (§8), or the container/Helm defect (§7) | [Upgrade guide](upgrade-guide.md) §4a |
| A stamped SQLite registry starts with the `unstamped` or `unknown` schema warning, and its path has `#`, `?` or `%` in a directory name | releases before this fix built the read-only URI from the raw path, so the guard read the wrong file (and could create an empty one there; delete it). Upgrade | [Upgrade guide](upgrade-guide.md) §4a |
| Server refuses with `Database schema revision v005 is not known to this build` (the `E-SKEW-AHEAD` refusal), or the init container crash-loops with Alembic's `Can't locate revision` for `v005` | the database was stamped by an old container/Helm migration step (§7) and the registry track ran before the MetadataStore track moved the stamp | Upgrade to a chart/image that migrates both tracks, or run `nova db upgrade --backend postgres` before the registry track: [Upgrade guide](upgrade-guide.md) §4b |
| `nova db upgrade` or the init container fails with `Refusing to migrate: both alembic_version (…) and alembic_version_metadata (…) hold a MetadataStore stamp` (or `… expected exactly one`) | the two version tables disagree; the stamp move never guesses | Inspect both tables and keep one stamp: [Upgrade guide](upgrade-guide.md) §4b |
| `make dev-up` prints `timed out waiting for novafabric-serve (60s)` (new in v0.110.0) | `make dev-logs` for a permission error under `/data/nova`; `ls -ln "${NOVA_DATA_DIR:-$HOME/novafabric-data}"` for the owner | §3a step 3b, then `make dev-up` again |
| `docker compose` stops with `NOVA_POSTGRES_PASSWORD is not set` (new in v0.110.0) | the compose file has no password defaults: run `python3 scripts/compose_bootstrap.py` | §3a |
| Compose preflight prints a FAIL (new in v0.110.0) | apply the `fix:` line printed under it, then run it again | [Installation](../installation.md#preflight-before-docker-compose-up-experimental) |
| `/readyz` fails, or the pod restart-loops | read the `checks` object in the `/readyz` body | [Incident runbook](incident-runbook.md) §1 |
| Every request returns 401 | the local token is in `$NOVAFABRIC_HOME/.server-token`; under systemd/containers it is not printed | [Incident runbook](incident-runbook.md) §2 |
| `nova verify` fails a check | read the itemised ✓/✗ lines. Treat a signature failure as an integrity incident | [Incident runbook](incident-runbook.md) §6 |
| Runs on disk but missing from the dashboard | restart `nova serve` (rebuilds its runs cache) | [Incident runbook](incident-runbook.md) §5 |
| Disk full under the home | free space with retention, not by hand-deleting capsules | [Incident runbook](incident-runbook.md) §4 |
| Restored capsule fails `nova validate` with `missing directory: inputs` | it was restored with v0.109.0 or earlier: §6 step 4 | §6 |
| A restore reports a failed step | it exits 1 and its per-step receipts name the step | [Backup & restore runbook](backup-restore.md) |

---

## What this page does not cover

- **Release engineering** (cutting a tag, the CI-green gate): [release process](../release-process.md).
- **The signed release manifest, the post-publication release check and the recovery paths for a
  broken release:** [Release manifest](../release-manifest.md#signed-manifest-on-the-github-release-experimental)
  and [release process](../release-process.md) §9 (experimental).
- **Linked above:** the complete air-gap wheelhouse
  with an offline verifier ([Air-gapped install](air-gapped-install.md) §8), the Compose secrets
  bootstrap, preflight and release bundle (§3a), the Kind install smoke for the chart (§1), and the
  single-host Ansible role (§1).
- **Reference pages:** [deployment matrix](deployment-matrix.md) (every path with its CI evidence) and
  [CI workflows](../ci.md) (every workflow, what it gates).
