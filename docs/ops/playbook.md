# Operator playbook: install, verify, back up, upgrade, recover

> **Written for NovaFabric v0.129.0** (tag `v0.129.0`, commit `d1406ea4`, released 2026-12-31).
> On 2026-12-31 the published v0.129.0 wheel, sdist, image and chart were checked as in §2.
> **§3 to §8 were not run with v0.129.0.** Where those sections report a run, it was made with
> v0.128.0 on 2026-12-30, and they say so. For v0.129.0 their commands were compared with the source:
> between the two tags the command modules of `nova doctor`, `validate`, `verify`, `seal`, `backup`,
> `restore` and `db`, the backup package, the Compose files and the Compose scripts did not change.
> Libraries that those commands call did.
> **Never run for this page, with any release:** a live Docker host (§3a steps 3 and 5 to 7, and its
> upgrade and roll-back), a Kubernetes cluster (`helm install`, `upgrade`, `rollback`, `list`), and
> Postgres (`pg_dump`, `--profile pg`, `--dsn`). Where CI ran one of these for this release, the step
> says so. What the source changes after v0.129.0 is in
> [its own section](#after-v01290-not-released-yet).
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

| Where it runs | Command | What you see on v0.129.0 |
|---|---|---|
| CLI (pip, uv, pipx) | `nova --version` | `novafabric 0.129.0 (build d1406ea41e627e871edccf3ba144888fd3c42ec0)`: the version and the commit it was built from |
| Python environment | `python -m pip show novafabric` | `Version: 0.129.0` |
| Container image | `docker run --rm --entrypoint nova ghcr.io/mskazemi/novafabric:0.129.0 --version` | the same line as the CLI (the image's own entrypoint waits for Postgres, so override it) |
| Container image (no run) | `docker image inspect <image> --format '{{index .Config.Labels "org.opencontainers.image.version"}}'` | `0.129.0` |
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
| Container / Compose | [Server deployment](server-deployment.md) Scenario 6. The source-tree compose file has no password defaults and comes with a preflight and a versioned bundle (§3a) | **experimental** |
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
- Kubernetes **1.37** and Helm **v3.22.1** for the chart (**experimental**): the versions `helm-kind.yml`
  installs, upgrades and rolls back it with. Helm 4 is untested. On the v0.129.0 release commit that
  gate also installed the published v0.128.0 chart, upgraded it to that source tree and rolled it back
  ([run 52942074521](https://github.com/MSKazemi/novafabric/actions/runs/52942074521)).

---

## 2. Check the release artifacts before you install them

What v0.129.0 publishes, and what each artifact carries:

| Artifact | Where | Integrity evidence | Check |
|---|---|---|---|
| Wheel + sdist | PyPI `novafabric` | SHA-256 digests on PyPI; GitHub artifact attestation (SLSA build provenance) signed by `publish-pypi.yml`; uploaded by Trusted Publishing (OIDC, no stored token) | 2a: **works today** (run for this page) |
| Wheel SBOM (CycloneDX) | artifact of the `publish-pypi.yml` run, not a release asset | none beyond the run itself. The step is `continue-on-error`, so a release can ship without one. The artifact expires (v0.129.0: 2027-03-31) | download it from the Actions run |
| Container image (amd64, arm64) | `ghcr.io/mskazemi/novafabric:<X.Y.Z>` | keyless cosign signature (Fulcio + Rekor) on the digest; GitHub attestation (SLSA provenance); BuildKit SBOM + provenance; trivy report as a run artifact; a fixable CRITICAL finding on either platform stops the release before the image is tagged or signed (**experimental**, see [release process](../release-process.md)) | 2b: **works today** (run for this page) |
| Helm chart | `oci://ghcr.io/mskazemi/charts/novafabric` | **experimental:** from v0.116.0, a keyless cosign signature and a GitHub attestation from `publish-chart.yml` on the OCI digest, and its `.tgz` SHA-256 in the signed release manifest once that is attached. v0.115.0 and earlier: no signature or attestation of its own | 2c: run for this page |
| GitHub Release | `v<X.Y.Z>` on the repository | release notes; the offline browser verifier `bundle-verifier.html` with its `.sha256`; and (**experimental**) `release-manifest.json` and the Compose bundle, each with its Sigstore bundle, attached after publication by the release check `verify-release.yml` once every channel passes | [Release manifest](../release-manifest.md#signed-manifest-on-the-github-release-experimental) |

Values for **v0.129.0**, read from PyPI and GHCR on 2026-12-31:

| Item | Expected value |
|---|---|
| `novafabric-0.129.0-py3-none-any.whl` SHA-256 | `59f9b4337cb75a03114e7085b76a1202992f188789d06e159573cacc0e92c9f7` |
| `novafabric-0.129.0.tar.gz` SHA-256 | `bec5e24203ba226c94b497feb1d2c0ff0eee6c3fa5bb49dcd2360d20e2fbabb9` |
| Image digest for tag `0.129.0` | `sha256:01a7bdb20e95df0fa6e83226f190802b0942b18a0297de281e974995db7eb723` |
| Chart `0.129.0` OCI manifest digest | `sha256:d1cda28aa089e2dc5fac7e31397faeeb41754b30cea0b864493a08140e68b399` |
| Chart `novafabric-0.129.0.tgz` SHA-256 | `0baed0716757c867e406438e5d5ec9ce5b4657f35c4a7332005e96266bf68463` |
| Signer of the wheel attestation | `https://github.com/MSKazemi/novafabric/.github/workflows/publish-pypi.yml@refs/tags/v0.129.0` |
| Signer of the image signature and attestation | `https://github.com/MSKazemi/novafabric/.github/workflows/release-image.yml@refs/tags/v0.129.0` |
| Signer of the chart signature and attestation | `https://github.com/MSKazemi/novafabric/.github/workflows/publish-chart.yml@refs/tags/v0.129.0` |
| OIDC issuer (all three) | `https://token.actions.githubusercontent.com` |

For another version, derive the same values from the same sources (the commands below print them).
Do not copy them from this page. **Experimental:** a signed, machine-readable release manifest that
carries the file hashes and the image digest is written after publication by the release check
`verify-release.yml`, which checks the channels from a clean runner, and attached to the GitHub
Release. The check runs daily, so a new release may not carry it yet. v0.129.0 was published at 17:20 UTC
on 2026-12-31. A check started by hand a few minutes later built the manifest and skipped its sign and attach
jobs ([run 53008525113](https://github.com/MSKazemi/novafabric/actions/runs/53008525113)), so on that day the
release carried no manifest yet. v0.128.0 carries one, and the signatures on it and on its Compose bundle
verified on 2026-12-30
([Release manifest](../release-manifest.md#signed-manifest-on-the-github-release-experimental)). v0.125.0
carries no manifest. The manifest
format (versions 1 and 2) is stable; the scripts and the release check that write, sign and check it are
experimental. **Experimental:**
`scripts/verify_airgap_release.py` checks a whole air-gap directory (artifacts, Compose bundle, image
archives) against such a manifest, offline
([Installation](../installation.md#air-gap-release-directory-experimental)). The script checks no
signature on the manifest, so it detects corruption and mix-ups, not a directory replaced together with
its manifest.

### 2a. Python package

1. Download the exact version without installing it:

   ```bash
   V=0.129.0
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

PyPI also serves a PEP 740 provenance record for the v0.129.0 wheel, written by the PyPI upload action.
This project documents no check for it. Step 3 is the documented one.

### 2b. Container image

Use a cosign 3.x client. The release signs with cosign v3.0.6 (pinned in the image release workflow),
and the check below was run with that version.

The signing workflow depends on the release: `release-image.yml` for v0.110.0 and later (the example
below), `publish-image.yml` for v0.109.0 and earlier. Put the right file name in both the identity and
`--signer-workflow`.

1. Check the signature with an exact identity, not a prefix match:

   ```bash
   V=0.129.0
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

3. Deploy by digest, not by tag. Tags such as `0.129.0`, `0.129` and `latest` can be moved; a digest
   cannot. Example: `ghcr.io/mskazemi/novafabric@sha256:01a7bdb20e95df0fa6e83226f190802b0942b18a0297de281e974995db7eb723`.

Docker Hub is an optional mirror that is pushed only when the repository has a Docker Hub token
configured. For v0.129.0, `docker.io/kazemi/novafabric:0.129.0` had the same digest on 2026-12-31. The
signature and attestation above are made for the GHCR reference.

### 2c. Helm chart

**Experimental:** from v0.116.0, `publish-chart.yml` signs the chart's OCI digest and attests its
provenance ([Release manifest](../release-manifest.md#signed-helm-chart-experimental)). The chart of
v0.115.0 and earlier has neither: pin its OCI digest and check the file against the signed release
manifest. Steps 1 to 4 were run for this page with Helm v3.22.1 and cosign v3.0.6; step 5 was not.

1. `helm pull oci://ghcr.io/mskazemi/charts/novafabric --version 0.129.0` prints a `Digest:` line.
   Compare it with the expected chart digest.
2. Check the signature and the provenance of that digest:

   ```bash
   V=0.129.0
   DIGEST=sha256:d1cda28aa089e2dc5fac7e31397faeeb41754b30cea0b864493a08140e68b399
   cosign verify "ghcr.io/mskazemi/charts/novafabric@$DIGEST" \
     --certificate-identity "https://github.com/MSKazemi/novafabric/.github/workflows/publish-chart.yml@refs/tags/v$V" \
     --certificate-oidc-issuer https://token.actions.githubusercontent.com
   gh attestation verify "oci://ghcr.io/mskazemi/charts/novafabric@$DIGEST" \
     --repo MSKazemi/novafabric \
     --signer-workflow MSKazemi/novafabric/.github/workflows/publish-chart.yml \
     --source-ref "refs/tags/v$V"
   ```

3. `sha256sum novafabric-0.129.0.tgz` must equal the expected `.tgz` value. When the release carries
   `release-manifest.json`, compare with its `helm-chart` entry too, after you have verified that file's
   signature
   ([Release manifest](../release-manifest.md#signed-manifest-on-the-github-release-experimental)).
4. `helm show chart novafabric-0.129.0.tgz`. `version` and `appVersion` must both be `0.129.0`.
5. Install from the file you checked (`helm install nova ./novafabric-0.129.0.tgz …`) and set
   `image.digest` to the image digest you verified in 2b. The bundled Postgres also needs
   `postgres.auth.password` or a Secret
   ([Helm README](../../deploy/helm/novafabric/README.md)).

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
   - pip: `python -m pip install "novafabric==0.129.0"`. Add only the extras you use, for example
     `'novafabric[server]==0.129.0'`; [Installation](../installation.md) lists them.
   - image: the digest you verified in §2b.
   - chart: `--version 0.129.0`, or the `.tgz` you verified in §2c.
3. Server, container and Helm paths: provision Postgres, TLS, auth and secrets yourself. Neither the
   package nor the chart does this for production. The chart's bundled Postgres is for evaluation only
   ([Helm README](../../deploy/helm/novafabric/README.md)).
4. Do not expose `nova serve` (the dashboard) beyond loopback as a substitute for a server. It is not
   read-only ([Installation](../installation.md), "Desktop").

### 3a. Single-host Docker Compose (experimental)

These steps apply to a checkout of the v0.129.0 tag. [Installation](../installation.md#docker-compose-stack-first-run) is the detailed page; this
is the order to run it in. Every script below is Python 3 standard library only. Steps 1, 2 and 4 were
run for this page on a copy of the v0.128.0 files, which v0.129.0 did not change; the others were checked
against the scripts and the `Makefile`, not run against a live Docker host.

| Step | Command (repository root) | Expected result |
|---|---|---|
| 1. Generate the secrets | `python3 scripts/compose_bootstrap.py` (or `make compose-bootstrap`) | `compose-bootstrap: generated NOVA_POSTGRES_PASSWORD` (and the ClickHouse, AGE and NATS ones); `deploy/docker/.env` is mode `0600`. Values are never printed, and a value already set is kept |
| 2. Check them | `python3 scripts/compose_bootstrap.py --check` | `compose-bootstrap: … is complete (mode 0600)`, exit 0. Exit 1 on a missing secret, a loose file mode or a leftover demo value |
| 3. Create the data directories | `DATA="${NOVA_DATA_DIR:-$HOME/novafabric-data}"; mkdir -p "$DATA/capsules" "$DATA/nova"` | both exist. Use the `NOVA_DATA_DIR` Compose will see: if you set it only in `deploy/docker/.env`, export the same value in this shell first |
| 3b. Hand them to the container user, when `id -u` is not `1000` | `sudo chown -R 1000:1000 "$DATA/capsules" "$DATA/nova"` | `ls -ln "$DATA"` shows owner `1000` on both. The container runs as uid 1000 (`deploy/docker/Dockerfile`); without this it cannot write its token and step 5 times out |
| 4. Preflight, read-only | `python3 scripts/compose_preflight.py` (or `make compose-preflight`; add `--profile prod` to the script for `make prod-up`) | one PASS / WARN / FAIL / SKIP line per check; exit 0 when nothing FAILs. Each FAIL carries a `fix:` line |
| 5. Start | `make dev-up` | builds the image from the checkout, starts `postgres` and `nova`, waits up to 180 s for `/livez`, then prints the dashboard URL and, separately, the session token. Paste the token into the connect form and treat it as a secret |
| 6. Check it | `docker compose -f deploy/docker/docker-compose.yml ps` | `postgres` and `nova` both report `healthy` |
| 7. Probe liveness | `curl -fsS http://127.0.0.1:4321/livez` | `{"status":"ok"}`. The port is bound to `127.0.0.1` only |

`make dev-up` builds the image from the source tree, so the image you run is not the signed one in §2b.
To run the signed image instead, build the versioned Compose release bundle from its digest
([Installation](../installation.md#compose-release-bundle-experimental)), or download it from a
GitHub Release (v0.110.0 is the first to carry one, signed). The release check attaches it, so a new
release may not have it yet: on 2026-12-31 v0.126.0, v0.127.0 and v0.128.0 carried it, and v0.125.0 and
v0.129.0 did not. The bundle's `README.md` carries its own verify, install, upgrade and rollback steps, and
`python3 scripts/compose_preflight.py --compose-file <bundle>/compose.yaml` checks an unpacked bundle.
On 2026-12-31 the release check built the v0.129.0 bundle from the tag and the published image digest,
deployed it, upgraded to it from the signed v0.128.0 bundle and rolled back
([run 53008525113](https://github.com/MSKazemi/novafabric/actions/runs/53008525113), job `compose-smoke`).

**Back up and upgrade the source-tree stack.** Dump PostgreSQL first, and copy the data directory:
`(umask 077; docker compose -f deploy/docker/docker-compose.yml exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" --format=custom "$POSTGRES_DB"' > pre-upgrade.dump)`.
Stop the stack (`docker compose -f deploy/docker/docker-compose.yml down`), check out the new version,
run steps 1, 2 and 4 again, and `make dev-up`. Step 1 keeps the secrets you have and adds any the new
version requires: 0.113.0 requires `NOVA_NATS_PASSWORD` for every profile. If you run the `prod`
profile and upgrade from before 0.113.0, back up the `nats-data` volume before you check out the new
version ([Upgrade guide](upgrade-guide.md#v01130--nats-credentials-and-other-breaking-changes)). The
`nova` container migrates the database when it starts. Never use `docker compose down -v`, which deletes
the volumes. A stack that still uses the old demo passwords needs
[Installation](../installation.md#upgrading-a-stack-created-before-this-change) before step 1.

**Roll back.** There is no schema downgrade (§8). Older code may not start on a database a newer
release migrated: v0.122.0 does not start on a v0.124.0 schema. The release bundle's `README.md`
("Roll back") gives the restore commands, which the release check runs for the bundle. They work for
this stack too with `-f deploy/docker/docker-compose.yml` added: keep the current database in a dump,
run `down`, remove the `pg-data` volume (`docker volume ls` shows its full name, which depends on the
project name), check out the previous version, start only `postgres`, re-create the `novafabric_app` and
`novafabric_migrator` roles, `pg_restore` `pre-upgrade.dump` in a single transaction, then start the
stack.

---

## 4. Check the install

**Status: works today** (the seal steps are **experimental**: NovaSeal is opt-in).

Run the smoke test in a throwaway home, so it touches neither your real capsules nor your real audit
log. `NOVAFABRIC_AUDIT_LOG_PATH` matters: the audit log location does not follow `NOVAFABRIC_HOME`.

1. Check the CLI and the environment:

   ```bash
   nova --version                 # novafabric 0.129.0 (build d1406ea4…)
   nova doctor --check-extras     # exit 0; lists each extra as complete or incomplete, with the install command
   ```

   A bare `nova doctor` checks nothing: it lists the `--check-*` flags and exits 0.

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
     nova doctor --check-storage                            # see step 3
   )
   ```

   With v0.128.0 every command exited 0. `timestamp_ok=None` is expected: no timestamp authority is
   configured, so the seal carries no trusted time ([Getting Started](../getting-started.md), "Seal your
   captures"). `nova verify` also ends with `Completeness: UNKNOWN`: a seal does not show that every
   event of the run was recorded. If `python3` is not on `PATH`, the capture still writes a capsule,
   records `status=failure` and exit code 127, and exits 127.

3. Read the storage report (the last line of the block). After the run it says
   `Schema version  not initialised` and `Migrations  pending`, and suggests
   `nova db upgrade --track registry --backend sqlite`.
   - Local mode does not need that step: capture, validate, verify, backup and restore all ran on a
     home in this state.
   - `nova db upgrade` needs the `server` extra (it imports Alembic and SQLAlchemy). On a base install
     it exits 2 and says which extra to install. With the `server` extra installed (run with
     v0.128.0) it succeeded, and the report then read `Schema version  1` and `Migrations  up to date`.

4. Server, container and Helm paths: also probe `/livez` and `/readyz`, and call `/v0/version` with a
   token ([monitoring](monitoring.md); [Helm README](../../deploy/helm/novafabric/README.md) shows how
   to read the pod's local token). Run with v0.128.0 against a local SQLite `nova server` only:
   `/readyz` reports `migrations` as `unknown` on an unstamped SQLite registry and still answers 200.

5. Remove the throwaway home: `rm -rf "$T"`.

---

## 5. Back up

The authoritative procedure is the [Backup & restore runbook](backup-restore.md). Back up before
every upgrade.

**Local mode. `nova backup create` / `nova backup verify` are experimental, and the run below was done
with v0.128.0.**

1. Create a backup set (registry snapshot via SQLite's online-backup API, capsules, state stores,
   redacted config, a manifest that is DSSE-signed when a local NovaSeal profile exists):

   ```bash
   nova backup create -o novafabric-$(date +%F).tar.gz
   ```

   The output lists a coverage row for every store. `keys: excluded` is the default. Signing keys are
   backed up separately ([NovaSeal key management](../novaseal-key-management.md)).
2. Check it offline: `nova backup verify novafabric-<date>.tar.gz`. Expect `Members: N ok / N total`
   and `✓ Backup set verified`. Exit 1 on any mismatch. The set carries its own signing certificate, so
   add `--signer-key <your signing.crt.pem>` to require that **your** key signed it (with a local
   NovaSeal profile: `$NOVAFABRIC_HOME/keys/novaseal/signing.crt.pem`; keep a copy off the host).
3. Store the set encrypted, with restricted access. It contains `dek.db`, the per-subject data keys
   (runbook, "Custody note").
4. Copy what the set leaves out: API tokens, signing keys, some policy and registry files, sessions,
   Evidence Bundles and other stores. The coverage table and `nova backup create --help` name them.

**Server mode (Postgres).** `pg_dump` **works today**. The verified set
(`nova backup create --profile pg -o <set>.tar.gz`, with the DSN in `NOVA_DSN`, never on the command
line) is **experimental** and was not run for this page. See runbook §1.2. Point-in-time recovery is
Postgres's job (WAL archiving or your provider's PITR).

---

## 6. Restore

**Local mode: `nova restore` is experimental, and the run below was done with v0.128.0. Postgres
restore: experimental, not run for this page.**

1. Restore into an empty home. A non-empty home is refused without `--force`, which moves the old data
   aside instead of deleting it:

   ```bash
   nova restore novafabric-<date>.tar.gz --home /path/to/empty-home
   ```

   It verifies the set first (you cannot skip this; `--signer-key` also pins who signed it), extracts, migrates to head, replays crypto-shreds,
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
   - The `extract` line can report an empty capsule directory recreated (`inputs/`, `outputs/`). That
     is expected.
   - `nova doctor --check-storage` can still read `Migrations  pending` on the restored home, although
     `nova restore` reported the registry schema at head. `nova db upgrade --track registry --backend
     sqlite` (`server` extra) records it, and the report then reads `up to date`.
5. Rehearse it with the scripted single-host restore drill, `scripts/backup_restore_drill.py`:
   [Backup & Restore Runbook](backup-restore.md) §1.8. It passed for this page with v0.127.0 making the
   set and v0.128.0 restoring it (`--backup-nova`, `--nova`). CI runs it on pull requests that touch the
   backup code and nightly, also with the latest published release making the set, and it passed on the
   v0.129.0 release commit ([run 52955932238](https://github.com/MSKazemi/novafabric/actions/runs/52955932238)).

Moving capsules between instances, rather than restoring one: `nova export-blob` + `nova import`,
**experimental** (runbook §1.7).

---

## 7. Upgrade

The authoritative procedure is the [Upgrade guide](upgrade-guide.md). The contract is N → N+1 for one
minor at a time (**works today** as a release gate). Skipping minors is outside it.

1. Read the release notes for each version you will cross ([`docs/releases/`](../releases/), section
   "Behaviour changes and upgrade notes"), and work through the upgrade guide's
   [list for this release](upgrade-guide.md#this-release-before-during-after-going-back). From v0.128.0
   that list is enough. From v0.127.0, add [v0.127.0 to v0.128.0](upgrade-guide.md#from-v01270-to-v01280).
   From v0.126.0, also add [v0.126.0 to v0.127.0](upgrade-guide.md#from-v01260-to-v01270).
   From v0.125.0, also add [v0.125.0 to v0.126.0](upgrade-guide.md#from-v01250-to-v01260). From v0.124.0,
   also add [v0.124.0 to v0.125.0](upgrade-guide.md#from-v01240-to-v01250). From v0.122.0 or older, also add
   [v0.122.0 to v0.124.0](upgrade-guide.md#from-v01220-to-v01240) and
   [from v0.122.0](upgrade-guide.md#from-v01220-before-during-after-going-back), which has the database
   migration. Changes that most often need action:
   - **v0.129.0:** `nova diff --assert-no-regressions` exits 2 when imported records lack a provider, model,
     request or reply, and with `--cycles` for runs without a system identifier (`nova capture --system-id`).
     `--require-faithful` can exit 4 in more cases. `--runner kubernetes` refuses an option name it does not
     know (exit 127). Saving or removing a view refuses a linked `.novafabric` or `.novafabric/views`
     directory. A capsule with `system_id` is refused by `nova validate` of earlier releases. The server's
     content search answers 504 after 10 seconds.
   - **v0.128.0:** exports refuse a capsule without a clean redaction proof. `nova seal verify` now reads
     the evidence files, so a never-sealed capsule that an earlier command rewrote fails. A protected label
     with a relative or blank policy path refuses every move. `nova diff --assert-no-regressions` exits 2
     when capture lost a call and nothing else differs. Every user that deletes or places holds must be
     able to open the new delete lock files.
   - **v0.127.0:** capture the recorded run of a CI replay gate again (a replay of an older capsule with
     masked output can read `not_compared`). Some capsule reads can answer 503 with `Retry-After` when
     busy.
   - **v0.126.0:** capture the recorded run of a CI replay gate again. The MLflow comparison, registry,
     feedback, score receipt and run lookup calls (**experimental**) refuse a Databricks address; the last
     three also follow no redirect.
   - **v0.125.0:** `nova redact` stops after 600 seconds unless you raise `--time-limit`. A legal hold is
     placed or released only when the audit log can take the record. Behind a reverse proxy, name it in
     `FORWARDED_ALLOW_IPS`, or all clients of `nova serve` share one limit on refused sign-ins.
2. Back up and verify the set with the **old** release, and copy what the set leaves out (§5).
3. Stop every writer: `nova serve`, `nova server`, running captures, retention sweeps, `nova api-proxy`
   and `nova mcp-proxy`. Do not run v0.128.0 or later and an older release on one store: the older one does
   not take the delete lock. When you come from v0.122.0 or older, replace the spool forwarder on HPC nodes
   first (upgrade guide).
4. Install the new version, pinned and checked (§2, §3): `python -m pip install -U "novafabric==<new>"`,
   with the extras you use.
5. v0.125.0 to v0.129.0 add no database migration. From v0.122.0 or older there is one (MetadataStore
   track): with the `server` extra, migrate **both** tracks with `nova db upgrade --backend postgres`,
   then `nova db upgrade --track registry --backend postgres`. Use `--backend sqlite` for SQLite.
   Postgres needs `NOVAFABRIC_METADATA_DSN` for the first and `NOVAFABRIC_POSTGRES_DSN` for the second
   (upgrade guide §4 and §4b). Without the `server` extra, skip this step: the local SQLite stores need
   no command.
6. Start one writer again: `nova server start --backend postgres` (server mode) or
   `nova serve --experimental` (dashboard).
7. Against the real home, run `nova doctor --check-storage`, `nova validate` and `nova verify` on a
   recent capsule, and `nova seal log verify` if you seal.

For this page, a sealed v0.127.0 SQLite home was upgraded this way to v0.128.0 (with the `server`
extra): `nova db upgrade` exited 0 on both tracks, and the older capsule validated and verified. This was
not repeated for v0.129.0.

Helm: `helm upgrade nova oci://ghcr.io/mskazemi/charts/novafabric --version <new> -f <your values file>`, keeping
`replicaCount: 1`. The chart stops the old pod first (`Recreate`) and its init container migrates. A
release older than v0.102.0 refuses to upgrade until you set `upgradeAcknowledged: true` (charts up
to 0.129.0 ask for it on every upgrade)
([Server deployment](server-deployment.md) Scenario 5). From chart 0.110.0, the bundled Postgres also
refuses until `postgres.auth.password` is set to the password the database already has (`nova` for the
old default; [upgrade guide §6](upgrade-guide.md#6-version-specific-upgrade-notes)). Not run for this
page.

> **Container and Helm server mode migrate both tracks** (works today, since v0.110.0). The image
> entrypoint and the Helm init container run the MetadataStore track
> (`nova db upgrade --backend postgres`) and then the registry track
> (`nova db upgrade --track registry --backend postgres`) against the one database. Each track keeps
> its own version table, so the server's schema guard reads only the registry stamp. A database an
> earlier image or chart stamped `v005` is repaired on upgrade by a one-time stamp move; the move
> refuses an ambiguous state instead of guessing ([Upgrade guide](upgrade-guide.md) §4b).

---

## 8. Roll back

Supported ([Upgrade guide](upgrade-guide.md) §7):

1. **Code back by one minor, schema left as it is** — only if the release you are leaving added no
   migration on either track. **v0.125.0 to v0.129.0 added none**, so from v0.129.0 you can install
   v0.128.0 again. What differs afterwards is listed under
   [Going back](upgrade-guide.md#going-back) for this release. One difference fails silently: v0.128.0
   ignores `--runner-option security_profile=restricted`.
   **v0.124.0 added one** (MetadataStore `v006` on Postgres, `v002` on SQLite), so to reach v0.122.0
   after it ran:
   - v0.122.0's `nova db upgrade` stops with `Can't locate revision identified by 'v006'` (or `'v002'`).
     The image, the chart and the systemd unit run it before the server, so they do not start, and
     `helm rollback` alone is not enough. Restore the pre-upgrade backup, or undo the one migration by
     hand: [Back to v0.122.0](upgrade-guide.md#back-to-v01220-from-metadatastore-v006).
   - A local SQLite install that does not run `nova db upgrade` can install the old version again after
     draining spools and finishing interrupted deletes
     ([Going back](upgrade-guide.md#going-back-from-v01220), which also names the few capsules v0.122.0
     cannot read).
2. **In general**, the server's schema guard refuses older code on a registry schema it does not know
   (`E-SKEW-AHEAD`, `src/novafabric/server/schema_skew.py`). `NOVAFABRIC_ALLOW_SCHEMA_SKEW=1` is the
   documented break-glass. It is unsupported for normal operation; unset it after the incident.
3. **Anything further, or a failed migration:** reinstall the version that wrote the pre-upgrade
   backup, then restore the backup with it (§6): a newer `nova restore` may migrate the data again.

For this page, after the §7 rehearsal with v0.128.0, v0.127.0 ran `nova db upgrade` on both tracks with exit 0,
validated and verified the old capsule and one that v0.128.0 had written, and its
`nova restore <set> --force` restored the pre-upgrade set.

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
| Server refuses to start: `Database schema is behind this build` (`E-SKEW-BEHIND`) | schema behind the code: same command as above | [Upgrade guide](upgrade-guide.md) §4a |
| Server refuses to start: `Database schema revision … is not known to this build` (`E-SKEW-AHEAD`) | old code on a newer schema (§8). For revision `v005`, see the next row | [Upgrade guide](upgrade-guide.md) §4a |
| The same refusal for revision `v005`, or the init container crash-loops with Alembic's `Can't locate revision` for `v005` | the database was stamped by an old container/Helm migration step and the registry track ran before the MetadataStore track moved the stamp | Upgrade to a chart/image that migrates both tracks, or run `nova db upgrade --backend postgres` before the registry track: [Upgrade guide](upgrade-guide.md) §4b |
| A stamped SQLite registry starts with an `unstamped` or `unknown` schema message, and its path has `#`, `?` or `%` in a directory name | releases before v0.112.0 built the read-only URI from the raw path, so the guard read the wrong file (and could create an empty one there; delete it). Upgrade | [Upgrade guide](upgrade-guide.md) §4a |
| `nova db upgrade` or the init container fails with `Refusing to migrate: both alembic_version (…) and alembic_version_metadata (…) hold a MetadataStore stamp` (or `… expected exactly one`) | the two version tables disagree; the stamp move never guesses | Inspect both tables and keep one stamp: [Upgrade guide](upgrade-guide.md) §4b |
| After an upgrade, `nova verify` exits 1 and new captures are unsealed, with `NovaSeal config error` on stderr | `nova doctor --troubleshoot` says `FAILED   sealing` and names the problem, such as an unknown key | [NovaSeal configuration](../novaseal-configuration.md#when-the-config-does-not-load) |
| `make dev-up` prints `novafabric-serve does not answer after 180s` | `make dev-logs` for a permission error under `/data/nova`; `ls -ln "${NOVA_DATA_DIR:-$HOME/novafabric-data}"` for the owner | §3a step 3b, then `make dev-up` again |
| `docker compose` stops with `NOVA_POSTGRES_PASSWORD is not set` (or another `NOVA_…_PASSWORD`) | the compose file has no password defaults: run `python3 scripts/compose_bootstrap.py` | §3a |
| Compose preflight prints a FAIL | apply the `fix:` line printed under it, then run it again | [Installation](../installation.md#preflight-before-docker-compose-up-experimental) |
| `/readyz` fails, or the pod restart-loops | read the `checks` object in the `/readyz` body | [Incident runbook](incident-runbook.md) §1 |
| Every request returns 401 | the local token is in `$NOVAFABRIC_HOME/.server-token` (`nova server`) or `.serve-token` (`nova serve`); under systemd and containers it is not printed to the log | [Incident runbook](incident-runbook.md) §2 |
| `nova verify` fails a check | read the itemised ✓/✗ lines. Treat a signature failure as an integrity incident | [Incident runbook](incident-runbook.md) §6 |
| Runs on disk but missing from the dashboard | restart `nova serve` (it adds new and changed capsules to its runs index) | [Incident runbook](incident-runbook.md) §5 |
| Disk full under the home | free space with retention, not by hand-deleting capsules | [Incident runbook](incident-runbook.md) §4 |
| `nova hold` exits 1, or the dashboard API answers 503, when you place or release a hold | the audit log cannot be written: check the disk and the permissions of the file | [Upgrade guide](upgrade-guide.md#from-v01240-to-v01250) |
| Placing a hold failed partway | run `nova hold list` before you place it again: the hold can be in effect | [Upgrade guide](upgrade-guide.md#from-v01270-to-v01280) |
| `nova redact` exits 2 at its time limit | nothing was rewritten, so treat the run as not redacted; pass `--time-limit SECONDS` | [CLI reference](../cli-reference.md) |
| After an upgrade to v0.126.0 or v0.127.0, a replay gate reads `not_compared` (exit 4 with `--require-faithful`) | masked output under the new rules: capture the recorded run again | [Replay modes](../architecture/replay-modes.md#masked-values) |
| After an upgrade to v0.128.0, an export exits 1 (HTTP 409) | the capsule has no clean redaction proof: for an unsealed capsule with none, `nova redact <capsule>` writes one | [Upgrade guide](upgrade-guide.md#from-v01270-to-v01280) |
| After an upgrade to v0.128.0, `nova seal verify` exits 10 on a never-sealed capsule | an evidence file differs from the manifest: find out whether an earlier release's command rewrote it, and treat it as an integrity incident if none did | [Upgrade guide](upgrade-guide.md#capsules-that-an-earlier-releases-commands-rewrote-v01280) |
| After an upgrade to v0.129.0, `nova diff --assert-no-regressions` exits 2 on runs that passed | a run names no system (`--cycles`), or an imported record lacks a provider, model, request or reply: capture with `--system-id`, or report the field at the source | [Upgrade guide](upgrade-guide.md#this-release-before-during-after-going-back) |
| After an upgrade to v0.129.0, a replay gate outside Linux exits 4 with `--require-faithful` | the workload loads a compiled library that is in no list: run the gate on Linux | [Replay modes](../architecture/replay-modes.md#unlisted-compiled-libraries) |
| `--runner kubernetes` exits 127 before anything is submitted | a `--runner-option` name it does not know | [Operator guide](../operator-guide.md#34-kubernetes-kubernetesrunner) |
| A restore reports a failed step | it exits 1 and its per-step receipts name the step | [Backup & restore runbook](backup-restore.md) |

---

## After v0.129.0: not released yet

**Status: experimental.** These changes are in the source and in no release. Nothing here was run for this
page. Only what changes a step above is listed; [`changelog.d/`](../../changelog.d/README.md) holds an
entry for each change until a release folds them into the [changelog](../../CHANGELOG.md).

**Check and install (§2, §3):**

- `nova verify` refuses an Evidence Bundle with a member name that is not a plain relative path, and warns
  about names that can land on one file on macOS or Windows.
- The chart takes `image.requireDigest: true` (off by default), which refuses an image named by a tag
  alone, and refuses `replicaCount` above 1.
- Compose: the healthcheck works with native TLS; before, `nova` never became healthy. The release bundle's
  steps write database dumps readable by you only and keep `NOVA_DATA_DIR` in `.env`.

**Check before you upgrade to it (§7):**

| Change | What to do |
|---|---|
| The chart asks for `upgradeAcknowledged: true` only when the running Deployment is older than chart 0.102.0 or cannot be read (`helm template --is-upgrade`, `helm upgrade --dry-run=client`). | nothing; charts up to 0.129.0 still need it on every upgrade |
| The JanusGraph chart admits connections from its own namespace only, where the cluster's network plugin enforces NetworkPolicy. | allow other clients first: [upgrade guide](upgrade-guide.md) §6 |
| A Kubernetes runner pod gets no service account token. | name the account with `--runner-option service_account=<name>` if the workload calls the Kubernetes API |
| `nova diff --media --assert-no-regressions` gates: exit 1 on a media difference, 2 when that cannot be established. It exited 0 before. | run your gate once |
| `nova server` runs at most `replays.max_concurrent` replays (default 16) and answers 503 beyond that. | clients retry after `Retry-After` |
| A webhook URL that names a publicly routable cloud platform address is refused. | check your webhooks; `server.webhooks.allow_internal_targets` turns the filter off |
| A token or API key whose subject is no stored `userName` is refused when every user with that `externalId` is deactivated or deleted. | check what your identity provider sends as `externalId` |
| A keyring name whose key file belongs to another name is refused. | the message names the file; use a key of its own for each name |
| Support bundles and exports use redaction ruleset `adr0187-v32`. | a consumer that matches `redaction_ruleset` accepts it |

**Roll back:** the upgrade guide will list what differs when this is released.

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
