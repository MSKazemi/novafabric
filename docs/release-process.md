# Release Process

Follow these steps to cut a NovaFabric release.

## 0. Migration compatibility rule (ADR-0180, expand-contract)

Every Alembic migration shipped in a release MUST be backward-compatible with
the previous minor version's code (the N/N+1 window): additive changes first
(new tables/columns nullable or defaulted), destructive contraction (drops,
renames, type narrowing) only after one full minor cycle in which no shipped
code path needs the old shape. A release containing a migration that breaks
the previous minor's code against the new schema is **blocked** until the
migration is split. Rationale and the full posture (single-writer
active-passive, fencing invariant): ADR-0180.

## 0a. API removal rule (ADR-0188, deprecation register)

A `/v0` endpoint listed in the deprecation register (`docs/api-reference.md`,
"Deprecation register") may be removed only in a release that is ≥ its
earliest-removal release and is a **minor** bump pre-1.0 (`0.Y.0`) / **major** bump
post-1.0 (`X.0.0`). The removal lands in the same change that bumps `pyproject.toml`
to that release, and its register row stays, recording the release in the
**Removed in** column. `tests/test_deprecation_removal_gate.py` (part of the unit
suite, so of every gate in step 1) fails the release otherwise.

## 1. Run tests

```bash
make test-par   # the whole suite as CI's `unit` shards run it (--cov=novafabric, --cov-fail-under=90)
```

Required: all tests pass, coverage ≥ 90%.

In CI the same suite runs as six duration-balanced `unit` shards (ADR-0316); a
`coverage` job then enforces the 90% floor over their union and proves that every
test ran in exactly one shard. To reproduce one shard locally:
`make test-shard SHARD=3/6`.

## 1a. Run the NovaSeal latency gate (median gate + NovaSeal p99 tail alarm)

```bash
make benchmark
# or directly:
uv run pytest tests/seal/test_benchmark.py -v --benchmark-json=.benchmark-results/seal_latency.json
```

Required: `NovaSeal.seal()` median < 50 ms over 100 rounds (`seal.seal-call.median` in
[`docs/slo.md`](slo.md)). A p99 ≥ 200 ms (`seal.seal-call.p99`) is a **non-blocking tail
alarm** — a `SealTailLatencyAlarm` warning and a `::warning::` annotation in CI. One alarm
on a shared runner is scheduler noise; the same alarm on consecutive runs is a regression
to investigate before tagging.

## 1b. Verify the remaining CI gates are green

More blocking gates run in CI on every push. A release must not be tagged while any
is red on `main` — and it cannot be published either: every tag-triggered workflow
first requires `ci.yml` and the other mandatory release checks on the tagged commit
(step 7). Check the Actions tab, or run locally as below:

- **`lint`** — `uv lock --check`, `ruff check src tests scripts`, the `nova`
  CLI smoke test (steps 2 and 4), and the dashboard API contract guard
  (`uv run python scripts/check_api_contract.py`); the fast signal, ~1–2 min.
- **`coverage`** — combines the `unit` shards' coverage and enforces the 90% floor
  over the union; fails if any test ran in no shard or in two.
- **`capture-overhead-gate`** — capture-overhead p95 (`make benchmark-capture`; p95
  < 2.0 s over 30 rounds).
- **`golden-capsule`** — builds the wheel, installs it into a clean venv and runs from it
  the EvidenceLab walkthrough (zero-key, then `--profile signed-offline --require-verified`),
  which also plants made-up keys in a run's inputs and fails if any file it writes holds one,
  the replay-fidelity oracles in `tests/replay/fidelity`, and one test that mocked replay of
  a default-level capsule never reports success. It adds up the replay-fidelity tests' own
  durations (`scripts/check_corpus_budget.py`): a warning at five minutes, a failure at seven
  and a half. It also runs
  `tests/test_golden_capsule_compat.py` against the sealed capsule pairs committed under
  `tests/fixtures/golden-capsule/` (`v0.109.0-evidence-lab` was written by the released
  0.109.0 wheel from PyPI): the installed `nova` must still validate, verify offline (pinned
  local CA, then none) and diff them as the fixture's `expected/` says, and must refuse eight
  altered copies, each for its own reason. A year before a fixture's signing certificate
  expires, the job fails and asks for a new fixture directory
  (`scripts/gen_golden_capsule.sh --pypi <version>`). Any skipped or xfailed test fails the job, and
  every `force-include` target must be present in the installed wheel. The wheel is built
  from the checkout, not the one `publish-pypi.yml` uploads. Synthetic fixtures and a
  loopback model only. The walkthrough and the replay oracles run in a network namespace that has
  a loopback interface and nothing else (`scripts/loopback_only.sh`, Linux), so an outside
  connection from the workload or the code under test fails in the kernel.
- **`web`** — the Astro site + dashboard build and typecheck (`make site`).
- **`browser-gates`** — the built dashboard in Chromium (Playwright, mocked API): DOM and heap
  budgets, proof status, keyboard journeys, axe scans and every other `tests/e2e` spec
  (`npm run build`, then `npm run test:browser-gates` in `ui/dashboard/`), then a live smoke
  against a real `nova serve` (`npm run test:live`).
- **`integration`** — the testcontainers tier (`uv run pytest tests/integration` with
  Docker available; CI installs with `--all-extras`).
- **`sdk-ts`** — the TypeScript SDK in `packages/nova-sdk-ts`: type check, vitest, the check that
  `src/types.gen.ts` still matches `api/openapi.yaml` (`npm run check:drift`), and ESM and CommonJS
  consumption of the built package.
- **`ci-ok`** — runs after all of the above, even when one of them failed, and fails unless every
  one of them concluded `success` or `skipped`. It checks out nothing and runs no tests of its own:
  it is the single, stable check name that `main` requires: since 2026-12-06 a ruleset refuses a
  merge or push to `main` until `ci-ok` passed on that commit
  (see [CI workflows](ci.md#what-actually-gates-what-works-today)).

This section exists so the documented release gate names every job in `ci.yml` — guarded by
`tests/docs/test_support_policy.py`, which fails when a job is added there without being
documented here. Note the guard's scope: it reads `ci.yml` only, so a job in a *separate*
workflow file is not covered by it. (The `unit` job's exact command parity is separately guarded
by `tests/docs/test_makefile_matches_ci_gate.py`.)

## 1c. What the tag run will be the first to execute

`publish-pypi.yml`, `release-image.yml` and `publish-chart.yml` fire only on a `v*` tag (PyPI
wheel + sdist, GHCR image, Helm chart). Nothing on a pull request runs them, so their actions are the one part of the pipeline a green PR says nothing about.

`release-toolchain.yml` covers most of that gap: on any change to the publish path it runs the
same toolchain with publishing disabled — buildx build with `push: false` passing every input the
release step passes, cosign installed and run, chart linted and packaged. Its action versions are
held identical to the publish workflows by `tests/docs/test_release_toolchain_matches_publish.py`,
because a smoke test pinned to different versions is a green check that proves nothing.

Things it still cannot cover, so a tag run is their first execution:

- **`docker/login-action`** — needs real registry credentials, which must never be exposed to a
  pull request. A login failure is at least loud and immediate.
- **`cosign sign` and `actions/attest-build-provenance`** — both need the OIDC identity of a tag
  run. The installer is proven; the signing call is not.
- **arm64** — the smoke build is `linux/amd64`, so emulation is exercised only at release.
- **The copy to GHCR and Docker Hub** (see below) — `release-toolchain.yml` runs the real scan
  gate and the real promotion script against fixtures and two local registries, never against
  GHCR or Docker Hub.

After a release, check those in the run log rather than assuming them.

### The built wheel is run before it is uploaded (experimental: no tag run has executed it yet)

`publish-pypi.yml` builds its own wheel and sdist, so CI's wheel jobs say nothing about the files
that are uploaded. Its `smoke` job installs the built wheel into a clean venv, with the core
dependencies at the versions and hashes in `uv.lock`, and `publish` does not run unless all of
this holds (`scripts/smoke_built_wheel.py`):

- the wheel's requirements are satisfied (`uv pip check`);
- the installed version is the tag's version, and `nova --version` names the tagged commit;
- every `force-include` target in `pyproject.toml` is in the installed package;
- `nova capture` of a trivial command writes one capsule, and `nova validate` accepts it.

The dashboard of an installed wheel is checked earlier, in CI's `golden-capsule` job
(`scripts/smoke_wheel_dashboard.py`): with the `serve` extra and no network, `nova serve` must serve
the dashboard and topology pages and every file they load, and list a run captured before. The
installed dashboard files must also be exactly those of `serve/static-manifest.json` (path, size and
sha256), which the build wrote: none missing, none added, none changed. The server and the
dashboard's scripts must both name the installed version. That is a
wheel CI builds from the same commit, not the uploaded file, and no browser runs the pages there.

The sdist is not installed on its own: `uv build` builds the wheel from it. A user's install
resolves dependencies afresh, which this job does not; `verify-release.yml` does, after
publication.

**The other three channels wait for the same job.** In `release.yml`, `release-image.yml` and
`publish-chart.yml` the reusable gate has a second job, `built wheel`
(`require_green_ci.py --wheel-smoke`). It reads the newest `publish-pypi.yml` run of this tag and
commit, and passes only when its `Smoke the built wheel` job concluded `success`. A failed,
skipped or cancelled smoke, a finished run without it, an unreadable answer, no run of the tag
within 5 minutes, or no result within 40 minutes fails it, and those workflows publish nothing.
No wheel is built or smoked a second time. `publish-pypi.yml` turns that job off
(`wheel-smoke: false`), since its `publish` job already needs `smoke`. A manual run of the image
or chart workflow on a tag reads the same result. See "If the gate refuses" for recovery.

### The build commit is stamped into every artifact (works today)

A release candidate and the release cut from it carry the same version, so each release
artifact records the commit it was built from (`build_sha`), and a release run fails when one
reports `unknown`:

- **Wheel** — `scripts/build_stamp_hook.py` (a hatch build hook) writes `novafabric/_build_info.py`
  into the wheel from `NOVA_BUILD_SHA`, else from `git rev-parse HEAD`. `publish-pypi.yml` sets
  `NOVA_BUILD_SHA` to the tag's commit and `NOVA_REQUIRE_BUILD_SHA=1` (a build with no commit
  fails), then runs `scripts/check_build_stamp.py wheel` before attesting anything.
- **Image** — `release-image.yml` passes `--build-arg NOVA_BUILD_SHA=<commit>`; the Dockerfile's
  builder stage stamps the wheel it builds. After the build, before the scan, the workflow runs the
  candidate digest on each platform and requires `nova --version` to print that commit.
- **Chart** — `publish-chart.yml` writes the commit into the `novafabric.ai/build-sha` annotation of
  `Chart.yaml` before `helm package`, and checks the packaged chart. The Deployment carries it as
  the same annotation.
- **After publication** — `verify-release.yml` installs the published wheel, runs the published image
  and pulls the chart, and requires each to report the tagged commit.

`nova --version` prints `novafabric X.Y.Z (build <commit>)` for a stamped build, and `/api/version`
reports `build_sha` with `build_sha_source: "stamp"`. An installed wheel or image made without a
commit (for example a plain `docker build`) is unstamped and says `unknown`. A source checkout shows
its git commit labelled as not a release build (`novafabric X.Y.Z (git <commit>, not a release
build)`, `build_sha_source: "git"`); the release checks accept only a stamp, so that form fails them.
The commit is never guessed. The airgap bundle's wheel and chart are
not stamped yet (**planned**).

### The image gate: scan the candidate before any production tag exists (experimental)

*Status: experimental. Covered by tests, and executed by tag runs: the v0.122.0 run
([51460417548](https://github.com/MSKazemi/novafabric/actions/runs/51460417548)) passed every step in the order below.*

The gated workflow is `.github/workflows/release-image.yml`. It replaces `publish-image.yml`, which
published every release up to and including v0.109.0 and pushed the image before scanning it. The
new name matters: a manual dispatch runs the workflow file of the ref it is started on, and every
tag up to v0.109.0 still carries `publish-image.yml`. That old file is no longer on `main`, so
GitHub lists it as `deleted` and will not start it by hand (a manual run needs the workflow file on
the default branch), while the gated workflow keeps its own name.

`release-image.yml` does not push the image to a production registry before it has scanned it.
Within the one `image` job, in this order (a credential-free `check-tags` step first fails a
non-semver `v*` tag or an empty tag set in seconds, before the build). Steps 1 to 3 run on every
run; steps 4 to 6 run only on a `v*` tag ref (see "What a manual dispatch does"):

1. **Build once** (`linux/amd64` + `linux/arm64`, SBOM and provenance) into a throw-away registry
   that lives only for the job, bound to loopback. No GHCR or Docker Hub login exists yet.
2. **Scan that digest on each platform** with the pinned trivy
   (`.github/actions/scan-candidate`). Fixable CRITICAL findings (the release scan policy), a scanner crash, a
   timeout or a missing platform fail the job. trivy scans only the runner's platform unless told
   otherwise, so each platform has its own gate step, and each writes a JSON report
   (`trivy-report-linux-<arch>.json`).
3. **Check the scan evidence** (`scripts/release_image.py check-reports`, no credential needed): a
   passing gate step proves trivy exited 0, not what it scanned. Every shipped platform must have a
   report that names the scanned digest, names the right architecture (trivy silently scans the
   runner's platform when it cannot honour `--platform`, which would turn an "arm64" scan into a
   clean amd64 report) and has no fixable CRITICAL finding.
4. **Only then** log in, copy **that digest** to GHCR (and to Docker Hub when `DOCKERHUB_TOKEN` is
   set) with `scripts/release_image.py promote`, and verify the destination bytes. `promote`
   re-checks the reports itself, so the copy cannot happen without them. A rebuild never happens
   after the scan.
5. **Sign and attest** the promoted digest. A signature does not follow a copy between registries,
   so it is made on the production digest.
6. **Last, move the release tags** with `scripts/release_image.py tag`, in this order: the
   immutable `X.Y.Z` first, then `X.Y`, then `latest`. Before writing `X.Y.Z` the script reads
   where it points: a different digest stops the run before any tag moves, and the same digest is
   left as it is (not written again). `X.Y.Z` is therefore never moved. On Docker Hub, a repository
   immutable-tags rule for `^\d+\.\d+\.\d+$` can enforce the same at the registry; that rule is
   a maintainer setting (see "Maintainer settings" below). GHCR has no equivalent setting, so on
   GHCR this script check is the guard. The moving tags never go backwards: before moving `X.Y` or
   `latest`, the script reads the `org.opencontainers.image.version` label of the image the tag
   points at now (the build sets it from the release tag). If that version is newer than the one
   being released, the tag is left where it is, with a notice in the run log, and the release
   continues. So a backport `v1.2.5` cut after `v1.3.0` moves `1.2` but not `latest`. A tag whose
   image has no such label, or a label that is not a version, is moved, with a notice.

A failed scan therefore leaves no release tag, signature or attestation in any registry. The copy
in step 4 is by digest alone (`DEST@sha256:...`), so no staging tag is visible. If the registry
refuses that tagless manifest push, `promote` retries automatically, in the same run, under the
digest-derived stage tag `scanned-<first 12 hex of the digest>`. That tag is outside the release
namespace (it does not start with a digit and is not `latest`), the run log carries a warning
naming it, and the destination bytes are verified as for the tagless copy. If the retry also fails,
the step fails and names both errors. Because the fallback is in the script, it needs no workflow
edit and so no new tag.

If the job fails *after* step 4 and before step 6, the scanned digest sits in the registry
untagged (or under its `scanned-…` stage tag if the fallback was used), signed or unsigned, and a
re-run is safe. If it fails *during* step 6 some tags may have moved. Re-running the same workflow rebuilds
the image, which gives a different digest, and the immutable `X.Y.Z` check then refuses it by
design; resolve that by tagging the already-scanned digest by hand
(`docker buildx imagetools create -t <repo>:<tag> <repo>@<digest>`) or by cutting the next patch
version.

#### What a manual dispatch does

`workflow_dispatch` runs the same `image` job as a tag push, with no inputs and no way to skip the
scan. What it does after the scan depends on the ref it is started on:

- **From a `v*` tag ref cut after this change** (`gh workflow run release-image.yml --ref vX.Y.Z`):
  the full release, identical to the tag push, including the immutable `X.Y.Z` and the `release`
  environment. It passes the same release gate, so evidence older than 24 hours is refused (step 7). A tag up to and including v0.109.0 has no `release-image.yml`; its old
  `publish-image.yml` is retired (see "Maintainer settings").
- **From any other ref** (a branch): **scan-only**, like the run that a push of a release commit
  to `main` starts (a change to `pyproject.toml` or `docs/releases/`). A scan-only run from `main` is the
  release gate's `oci-candidate-scan` evidence. The image is built from that commit into the
  job's throw-away registry, scanned on both platforms, and the reports are checked (steps 1 to 3).
  The run never logs in to GHCR or Docker Hub, and never promotes, signs, attests or tags anything;
  every step that could is skipped on a ref that is not a `v*` tag. The run uses no environment, so
  it never sees the Docker Hub token. Use it to check an image before
  tagging; the reports are attached to the run as `trivy-report-<sha>`. Like every run, it first
  waits for a green `ci.yml` run on that exact commit (the `ci-green` job accepts a push or a
  manual `ci.yml` run, and push CI runs only on `main`), so start CI on the branch first:
  `gh workflow run ci.yml --ref <branch>`, then dispatch the scan once it is green.

A branch build therefore never carries a release signature. Verify a release image against the
exact tag-ref identity of the workflow that published it, not a pattern that accepts any ref:

- releases up to and including v0.109.0:
  `https://github.com/MSKazemi/novafabric/.github/workflows/publish-image.yml@refs/tags/vX.Y.Z`;
- releases after v0.109.0:
  `https://github.com/MSKazemi/novafabric/.github/workflows/release-image.yml@refs/tags/vX.Y.Z`.

See [server deployment](ops/server-deployment.md) and the [operator playbook](ops/playbook.md).

#### If the job fails after the first tag moved

The tag steps run GHCR first, then Docker Hub. If the Docker Hub step fails (token, rate limit,
outage) the release is **half done**: GHCR carries `X.Y.Z`, `X.Y` and `latest`, the run is red, and
Docker Hub does not have the release. The image was already scanned, signed and attested, so
GHCR is consistent. Do **not** use "Re-run failed jobs" or re-run the workflow: that re-runs the
whole `image` job including the build, which produces a different digest, and the `X.Y.Z` check
then refuses it by design. The only recovery for a half-published release is a manual copy of the
already-promoted, already-signed digest, done by a maintainer who has push access to the Docker Hub
repository (`docker buildx imagetools create -t <hub-repo>:X.Y.Z <ghcr-repo>@<digest>`, then
`X.Y` and `latest`), or cutting the next patch version. Nothing is rolled back automatically.

The daily release check ([release manifest](release-manifest.md#signed-manifest-on-the-github-release-experimental))
checks `X.Y.Z` only. If that tag did not reach Docker Hub, the check stays red with "mirror
missing" while the release is the latest one, and passes once the copy is made. It does not look
at `X.Y` or `latest`, so copy those by hand even when the check is green.

Concurrency is per ref and commit (`release-image-<ref>-<sha>`, no cancellation). A `v*` tag cannot
be moved (the repository's tag rules), so two runs of the same tag share a group and queue behind
each other. Two **different** tags released at the same time run in parallel and race on `latest`
and on `X.Y`; the last writer wins. This predates the image gate and is not changed by it.

The scanner is pinned by hand to trivy `v0.76.2` in `.github/actions/scan-candidate/action.yml`
(an action input that Dependabot does not bump); before the gate the action's default, `v0.70.0`,
ran. A bump is a manual change that the `image-gate` job must pass.

The v0.122.0 tag run ([51460417548](https://github.com/MSKazemi/novafabric/actions/runs/51460417548)) copied the scanned
digest to GHCR and to Docker Hub, signed and attested it, and moved the tags. What no run is
recorded to have shown: the first push of a never-seen package, the automatic `scanned-…` stage-tag
retry against a real registry, and a moving tag left in place because it points at a newer version.
The `image-gate` job in `release-toolchain.yml` exercises the gate, the evidence check and the
promotion on every pull request that touches the publish path, but only against fixtures and local
registries. Its run on a GitHub-hosted runner
([run 47073773302](https://github.com/MSKazemi/novafabric/actions/runs/47073773302)) proved two
things the release job relies on: the `services:` registry bound to `127.0.0.1:5000` is reachable
from the job, and `TRIVY_PLATFORM` reaches trivy through `aquasecurity/trivy-action` (the
arm64-only vulnerable fixture fails on `linux/arm64` and passes on `linux/amd64`, and each report
names its own architecture).

The release gate takes its image scan from a scan-only run of `release-image.yml` on `main`
before the tag (step 7): the run the push of the release commit starts, or one started by hand. The scan inside the publishing run cannot be that evidence, since it
starts after the gate.

`publish-chart.yml` is a separate workflow: a failed image gate does not stop the Helm chart for the
same tag from publishing.

**The chart is installed into a cluster before it is pushed (works today).** The `kind` job of
`publish-chart.yml` calls `helm-kind.yml` at the tag's commit. It runs these steps:

1. Package the chart with the release version, using the same `helm package` flags as the push
   job.
2. Build an image from the same commit.
3. Run the full Kind lifecycle: install, authenticated smoke, upgrade, rollback, then an upgrade
   from the newest release older than the tag followed by a rollback. Releases before 0.110.0 are
   never used as the starting point: their stock chart crash-loops in server mode on one database.
   A release whose chart or image the registry reports as not found, such as one whose own gate
   or image scan failed, is passed over with a warning. Any other registry error fails the gate.

The `chart` job, the only one that pushes, needs `kind`. A chart that fails there never reaches
GHCR.

Two limits remain:
- The cluster runs an image built from the tag's commit, not the digest `release-image.yml`
  publishes. That workflow runs in parallel with this one, and nothing waits for it.
- The push job packages the chart again rather than pushing the file the gate installed. It uses
  the same Helm version (3.22.1) and the same flags, and a packaged chart holds the templates and
  values unrendered, so the two archives differ only in their file times.

If the gate fails on a real chart problem, fix it and release a new patch version. Its gate starts
from the newest release whose chart and image were published, so the failed version is skipped. If
the gate failed for an unrelated reason, such as a runner or network fault, re-run the tag run.

#### Maintainer settings

The workflows reference these settings; they live in the repository and registry settings, not in
any file, so nothing in this repository shows whether they are configured. Check them in the
settings pages before relying on them.

- **Retired: `publish-image.yml` was removed from `main`; GitHub lists it as `deleted`.** A
  workflow that is no longer on the default branch cannot be started by hand, and
  `gh workflow disable` refuses it as not active. Release tags go only on commits that contain
  `.github/workflows/release-image.yml`. A fix for an older release line first takes that workflow
  onto the branch (cherry-pick it), then is tagged.
- **GitHub Environment `release`** (Settings → Environments). The `image` job of
  `release-image.yml` runs in it on a `v*` tag ref, and the `chart` job of `publish-chart.yml`
  always does. Settings to apply:
  - Deployment branches and tags: **Selected branches and tags**, with the single tag rule `v*`
    (no branch rules).
  - Required reviewers: none. Creating the `v*` tag is the release gate (see "Tag rules" below).
  - Environment secret `DOCKERHUB_TOKEN`, moved from the repository secrets (delete the repository
    secret afterwards), so that only a job in this environment can read it.
- **GitHub Environment `pypi`**: `publish-pypi.yml` publishes from it, and the PyPI Trusted
  Publisher is bound to that name, so it is not renamed to `release`. Apply the same deployment
  tag rule (`v*`) to it, also with no required reviewer.
- **Docker Hub immutable tags** (repository settings → General → Immutable tags): enable for the
  rule `^\d+\.\d+\.\d+$`, so Docker Hub refuses to overwrite a released `X.Y.Z`. `latest` and `X.Y`
  stay mutable. GHCR has no equivalent setting.
- **Tag rules** (Settings → Rules): only repository admins can create `refs/tags/v*`, and a tag
  cannot be updated or deleted, which keeps a release tag, and so its concurrency group, pointing
  at one commit.

## 2. Run ruff

```bash
uv run ruff check src tests scripts
```

Required: zero errors.

## 3. Run mypy

```bash
uv run mypy src
```

Required: zero errors.

## 4. CLI smoke test

```bash
NOVAFABRIC_DB_PATH=/tmp/nf_smoke.db uv run novafabric register tests/fixtures/valid_model.yaml
NOVAFABRIC_DB_PATH=/tmp/nf_smoke.db uv run novafabric list
NOVAFABRIC_DB_PATH=/tmp/nf_smoke.db uv run novafabric inspect fraud-model@1.0.0
NOVAFABRIC_DB_PATH=/tmp/nf_smoke.db uv run novafabric validate tests/fixtures/valid_agent.yaml
NOVAFABRIC_DB_PATH=/tmp/nf_smoke.db uv run novafabric report
NOVAFABRIC_DB_PATH=/tmp/nf_smoke.db uv run novafabric report --format json
rm /tmp/nf_smoke.db
```

Required: all commands exit 0.

## 5. Update CHANGELOG.md

Pull requests do not edit `CHANGELOG.md`: each adds a fragment under `changelog.d/`
([format](../changelog.d/README.md)). **Fold the fragments before tagging**, with the release date (the UTC
day of the tag push):

```bash
uv run python scripts/fold-changelog.py --check
uv run python scripts/fold-changelog.py --version x.y.z --date YYYY-MM-DD
```

The first command validates the fragments and writes nothing. The second appends them to
`## [Unreleased]`, renames that heading to `## [x.y.z] - YYYY-MM-DD`, leaves an empty `## [Unreleased]`
above it and deletes the fragments. Entries written straight into `[Unreleased]` are kept. Then write the
summary paragraph under the new version heading by hand, and read the section once: the fold orders
entries, it does not edit them.

## 6. Bump version

Edit `pyproject.toml`:

```toml
version = "x.y.z"
```

and set the same version in `deploy/helm/novafabric/Chart.yaml`:

```yaml
version: x.y.z
appVersion: "x.y.z"
```

`tests/docs/test_release_metadata_is_consistent.py` fails when the chart and the
package disagree, and `publish-chart.yml` refuses to publish a tag that does not
match `Chart.yaml`.

Set it also as the `NOVAFABRIC_VERSION` default (and its usage comment) in
`deploy/ansible/ci/idempotence.sh`; `tests/docs/test_ansible_idempotence_workflow.py` fails
until it matches the newest CHANGELOG release.

Set it as well in both `version` fields of `integrations/mcp-registry/server.json`, the MCP
Registry metadata draft. `tests/docs/test_mcp_registry_draft.py` fails until it matches
`pyproject.toml`. Nothing publishes that file; a registry listing is a separate, manual step
([checklist](integrations/mcp-registry-checklist.md)).

So do the download pins in `docs/ops/infrastructure-as-code.md` and `docs/ops/aws-ec2.md`
(`V=` and every `novafabric-compose-x.y.z` name).

The pages and metadata files that state the current release move with it too: `README.md`
(`Beta: vx.y.z.` and the `@software` citation entry), `llms.txt` (two statements),
`CITATION.cff` (`version`, `date-released`) and `publiccode.yml` (`softwareVersion`,
`releaseDate`). `tests/docs/test_release_metadata_is_consistent.py` and
`tests/docs/test_publiccode_yml.py` fail until the versions match.

*Works today, run by hand.* That test is offline and does not replace the official validator. After
editing `publiccode.yml`, also run
[publiccode-parser](https://github.com/italia/publiccode-parser-go/releases) (a release binary).
It reads the URLs in the file, so it needs network access, and prints nothing when the file is
valid:

```bash
publiccode-parser publiccode.yml   # exit 0 = valid
```

A valid file does not list NovaFabric in any catalogue. Submitting it is a separate maintainer
decision.

*Works today.* Both API specs carry the package version, so regenerate them after the bump:
`uv run python scripts/gen_openapi.py` and `uv run python scripts/gen_openapi_dashboard.py`.
`tests/test_openapi_spec_version.py` and `tests/serve/test_openapi_dashboard_contract.py` fail
while a committed spec has the old number.

If the dashboard API changed since the last release, check its contract version too:
`uv run python scripts/check_api_contract.py` must pass. It sees additions and removals only.
A changed success shape or a removed field is a MAJOR bump of `API_CONTRACT_VERSION`; an addition,
or a refusal moving from a `200` body to a `4xx` status with a changelog migration note, is a MINOR
one. Check the second case by reading the release's changelog. The steps are in
[API reference, "Dashboard API contract version"](api-reference.md#dashboard-api-contract-version).
The tag you push becomes the baseline the next release is compared with. When the contract changed, add
the release and its contract to the table in the
[upgrade guide, "Dashboard and server versions"](ops/upgrade-guide.md#dashboard-and-server-versions).

## 7. Commit and tag

Release tags go only on commits that contain `.github/workflows/release-image.yml`. A fix for an
older release line first takes that workflow onto the branch (cherry-pick it), then is tagged.
Check before tagging: `git cat-file -e HEAD:.github/workflows/release-image.yml`.

The release gate below adds one more condition: the commit must be on `main`, because its evidence
comes from runs on `main`. A release of an older line, off `main`, is refused by the gate.

### What the release gate requires (experimental)

*Status: experimental. Covered by offline tests, and executed by tag runs: the v0.122.0 gate
([run 51460417548](https://github.com/MSKazemi/novafabric/actions/runs/51460417548)) found all nine checks below passed on the tagged commit. The wheel
smoke that three of the workflows also wait for is newer, and no tag run has executed it yet.*

The `ci-green` job of `release.yml`, `publish-pypi.yml`, `release-image.yml` and
`publish-chart.yml` (`.github/workflows/require-green-ci.yml`, `scripts/require_green_ci.py`)
passes only when each of these checks has evidence on the tagged commit:

| Check | Workflow | Runs on a push to `main` |
|---|---|---|
| `ci` | `ci.yml` | every push |
| `pip-audit` | `pip-audit.yml` | every push |
| `license-policy` | `license-policy.yml` | every push |
| `collector-ci` | `collector-ci.yml` | a push that changes its paths, `pyproject.toml` or `docs/releases/` |
| `npm-audit` | `npm-audit.yml` | a push that changes its paths, `pyproject.toml` or `docs/releases/` |
| `metadata-store-security-gate` | `metadata_store_security_gate.yml` | a push that changes its paths, `pyproject.toml` or `docs/releases/` |
| `golden-capsule` | the `golden-capsule` job of `ci.yml` | every push |
| `oci-candidate-scan` | `release-image.yml` on `main` (scan-only) | a push that changes `pyproject.toml` or `docs/releases/` |
| `helm-candidate-smoke` | `helm-kind.yml` | a push that changes `pyproject.toml` or `docs/releases/`; also nightly |

Evidence is a run that:

- is about the tagged commit, in `MSKazemi/novafabric`, from the workflow above;
- ran on `main` (a push, a manual run, or a scheduled audit or Helm smoke) and **was started
  before the tag was pushed**;
- is **at most 24 hours old** when the gate decides, counted from when the run was created
  (re-running it does not make it younger);
- completed with every required job `success`.

One job may be `skipped`: `ci-green / built wheel` in the `oci-candidate-scan` run. A run of
`release-image.yml` on `main` publishes nothing, so it skips the smoke of the built wheel by
design; the publishing run on the tag still waits for that smoke.

It fails closed. A missing or stale check, a failed, cancelled or skipped job, an API error or an
answer that cannot be read all block the release (the one exception is above). A run of the same
workflow on the tag itself never counts as evidence, but a failed one blocks. A run that is still
going is waited for, up to 100 minutes.

A passed gate expires. It records a deadline: when its oldest evidence turns 24 hours old, or 3
hours after the gate decided, whichever is later (the 3 hours let the jobs that follow finish).
Each job that publishes (the GitHub Release, the PyPI upload, the chart push and the image
promotion) refuses after that deadline, or when the gate recorded none. So "Re-run failed jobs",
which keeps the passed gate job, cannot publish on stale checks days later.

The checks above are all evidence from before the tag. One result exists only after it: the smoke
of the wheel the tag built (§1c, "The built wheel is run before it is uploaded"), which the GitHub
Release, the image and the chart also wait for.

A manual run (`workflow_dispatch`) of `publish-pypi.yml` or `publish-chart.yml` on a ref that is
not a `v*` tag publishes nothing: the gate fails it, and the jobs that hold a publishing
permission also require a `v*` tag themselves. `release.yml` starts on a tag push only. A manual
run uses the workflow file of its ref, so these conditions do not protect against a branch that
edits them; the environment rules in "Maintainer settings" do, and only repository admins can
create `v*` tags.

#### What the gate does not check

The release verdict is enforced in part only. No mandatory check is skipped: one that the gate
cannot evaluate blocks the release.

| Not checked | What happens instead | Why it is not checked |
|---|---|---|
| Golden-capsule artifact (#225) | The gate requires the `golden-capsule` job to succeed. The artifact it uploads is not downloaded or read. | The offline receipt check is not connected to the gate, and what the artifact must be evidence about (the source commit or the published wheel) is not decided. |
| The published image and chart themselves | The gate's scan and Helm smoke are of the release commit, built before the tag. The publishing runs build again, then scan the image (`release-image.yml`) and install the chart (`publish-chart.yml`) before pushing. | Candidate artifacts are not built once and promoted. |
| Build integrity (#220) | The tests that require pinned build inputs run in the `unit` jobs, so `ci` covers them. It was removed from the mandatory list. | No workflow or job produces separate build-integrity evidence for a commit, so a mandatory entry could never be met. |
| Owner authorization | Only repository admins can create a `v*` tag. The publishing environments have no required reviewer (see "Maintainer settings"), and `release.yml` uses no environment. | No record ties an authorization to a tag, commit and policy version, and who may authorize and where that is stored is not decided. |
| Promotion state (in progress, published, partial) | Each channel refuses or skips an existing version in its own way (see "When a channel is missing or wrong"). | Nothing records the state across channels. |

Also outside the gate:

- Workflows that are not in the table of required checks, such as CodeQL and Scorecard, are not
  consulted.
- A check that passed is not fetched again while the gate waits for another one, and no check is
  fetched again after the gate job has passed. Publishing jobs compare the clock with the gate's
  deadline only.
- The gate script is checked out from the tag itself, so it guards against mistakes, not against a
  commit that edits it.

The wider decision that would also block on authorization and promotion state is report-only
([release verdict design](release-verdict-design.md)).

### Steps

```bash
git add CHANGELOG.md changelog.d pyproject.toml deploy/helm/novafabric/Chart.yaml \
    integrations/mcp-registry/server.json README.md llms.txt CITATION.cff publiccode.yml \
    docs/ops/infrastructure-as-code.md docs/ops/aws-ec2.md
git commit -m "chore: release vx.y.z"
git push origin main                  # the commit only, no tag yet

# The push of the release commit starts every check in the table above by itself, the
# path-filtered ones too (release-image.yml scan-only). Only if one is missing or older than
# 24 hours, while that commit is still the head of main: gh workflow run <file> --ref main

# when every run is green, ask the gate's question before there is a tag:
GITHUB_TOKEN=$(gh auth token) python3 scripts/require_green_ci.py \
    --repo MSKazemi/novafabric --sha "$(git rev-parse HEAD)" --pre-tag vx.y.z

git tag vx.y.z
git push origin vx.y.z                # within 24 hours of the oldest run
```

Do not push the commit and the tag together: the runs on `main` would not be there before the tag.
A manual run takes the head of `main`, so hold other merges if you have to start one. The
`--pre-tag` command prints one line per check, with the command for each missing one, and exits `0`
only when the gate would accept the commit (`1` when it would not, `2` when it cannot tell).

Pushing the tag is the decision to publish. Only repository admins can create a `v*` tag, and no
human approval follows: the publishing jobs run as soon as the gate and their other prerequisite
jobs pass.

### If the gate refuses

- **A run on `main` failed for a transient reason, and it was started before the tag:** re-run that
  run, then re-run the failed tag workflow. This works only while the run is under 24 hours old.
- **A check has no run started before the tag, or only a stale one:** that tag cannot pass. Release
  tags are immutable, so fix the cause and cut the next patch version. A release may then be partly
  published; see "When a channel is missing or wrong" below.
- **A later job of a tag workflow failed, after the gate passed:** use "Re-run failed jobs", which
  keeps the passed gate job, before the gate's deadline (above). After it, the publishing job
  refuses, and "Re-run all jobs" runs the gate again, which refuses evidence older than 24 hours.
  The channel then stays unpublished for that version: cut the next patch version.
- **The `built wheel` job fails in the release, image or chart workflow:** open the
  `publish-pypi.yml` run of the tag. If its smoke (or its gate) failed for a transient reason,
  "Re-run failed jobs" there first, then in each of the other three workflows. If it is only still
  running, re-run the other three once it has passed. If the wheel does not work, nothing was
  published on any channel: fix it and cut the next patch version.

The image job also fails closed on the vulnerability scan: when `release-image.yml` fails in its
scan step, **no image tag for that version exists** in GHCR or Docker Hub (see §1c, "The image
gate"). Fix the finding, then cut a new tag; a re-run of the failed tag run rebuilds the image and
re-scans it, so it only helps if the finding came from the scanner database or a transient error.
The trivy JSON reports for both platforms are attached to the run as `trivy-report-<sha>`.

## 8. GitHub release

There is no manual step: pushing the tag runs `.github/workflows/release.yml`, which
creates the GitHub Release from `docs/releases/<tag>.md`. Write that file **before**
tagging — its first H1 becomes the release title and the rest the body; the tag run
fails if the file is missing.

The same job attaches the offline browser verifier from the tagged commit:
`bundle-verifier.html` and `bundle-verifier.html.sha256` (`<hex>  bundle-verifier.html`, checked
with `sha256sum -c`), never replacing an asset already there. When both are attached already, the job
fails unless both the attached page and its `.sha256` match the page at the tag. Releases from v0.114.0 on carry
them; the hash file is not signed
([browser verifier](browser-verifier/README.md#get-the-page-and-check-it)).

## 9. After publication: the release check (experimental)

`.github/workflows/verify-release.yml` checks a release after its channels are published, from a
clean runner, and needs no manual step. Its daily run takes the latest GitHub Release: it downloads
the wheel and sdist from PyPI, the image digest from GHCR and the chart from the OCI registry, checks
their hashes, signatures and attestations against the tag and its commit, compares the chart with the
tagged source and checks that it deploys that image. From v0.116.0 (**experimental**; [recorded result](release-manifest.md#signed-helm-chart-experimental)) the chart must also carry the signature and attestation `publish-chart.yml` makes for its
OCI digest; a chart of an earlier release is checked against the source only. A separate job with no token installs the wheel
and runs `nova --version` in the image. When everything passes and the Release has no manifest
yet, it signs `release-manifest.json` keyless and attaches it with its Sigstore bundle
([Release manifest](release-manifest.md#signed-manifest-on-the-github-release-experimental)).
It also builds the Compose bundle from the tag, pinned to the checked image digest, deploys it
on the runner with Docker Compose (`scripts/compose_bundle_smoke.py`: start, auth, a sealed
capture, restart and persistence), upgrades to it from the previous release's signed bundle,
rolls back and restores the pre-upgrade backup (`--upgrade-from`, the bundle README's steps), and only then signs and attaches
`novafabric-compose-<version>.tar.gz` the same way
([Installation](installation.md#compose-release-bundle-experimental)).

To check a release on demand (the run only checks unless `attach` is set):

```bash
gh workflow run verify-release.yml -f version=X.Y.Z
# v0.109.0 and earlier were signed by the retired image workflow:
gh workflow run verify-release.yml -f version=0.109.0 -f image-signer=publish-image.yml
```

A daily run that finds a channel not yet published (a publishing run still going, or one that
failed) fails, for example because PyPI has no such version, and the scheduled-run alert opens an
issue for it. The issue closes on the first green daily run after every channel is published.

**Then refresh the operator playbook (manual).** [Operator playbook](ops/playbook.md) names one release,
with its hashes, digests and signer identities, and nothing updates it. Once the release check has
passed, run the page's §2 and §4 to §6 against the new version and update the page in a pull request.

### When a channel is missing or wrong

The check detects; nothing is repaired or rolled back automatically. What each channel allows:

| Channel | What can be done | Limitation |
|---|---|---|
| PyPI | A project owner can **yank** the version on pypi.org (PEP 592): pip then skips it unless the exact version is pinned. Re-run a failed `publish-pypi.yml` tag run when nothing was uploaded, before the gate's deadline ("If the gate refuses"). | A file name can never be uploaded again, even after deletion. A wrong file is fixed only by a new version. |
| GHCR image | A failed publish: §1c, "If the job fails after the first tag moved". The release script never moves `X.Y.Z`; `X.Y` and `latest` move with the next release. | GHCR has no immutable-tag setting, so the script is the only guard on `X.Y.Z`. Users pin the digest (Operator playbook §2b). |
| Helm OCI chart | Re-run the failed `publish-chart.yml` tag run before the gate's deadline. Before pushing, it pulls the version: a version that is not published yet is pushed; one already published with the same files is left as it is and the run succeeds; one published with other files is refused, as is any registry answer other than "not found". | A re-run packages the chart again, which gives a new digest, so the guard compares files, not digests. GHCR has no immutable-tag setting, so a push outside this workflow can still overwrite a version; once a manifest is attached, the release check fails on that change. |
| GitHub Release | Edit the notes to mark the release as broken and point to the fix. If the run reports that only one of `release-manifest.json` and its `.sigstore.json` bundle is attached (an interrupted upload), delete that one asset; the next run attaches both. The same applies to `novafabric-compose-<version>.tar.gz` and its `.sigstore.json`. | A manifest or bundle asset is never replaced by the workflow. Tag rules keep `refs/tags/v*` from being moved or deleted. |

In every case the supported fix is a new patch release: only the latest release gets fixes
([support policy](support-policy.md)).
