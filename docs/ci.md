# CI workflows: matrix and audit

This page lists every GitHub Actions workflow in `.github/workflows/`: what starts it, what its jobs
check, what it gates, and how it is configured. It also lists what the audit for issue #217 found.
It describes the tree as of 2026-11-27 and the run history up to that date; the merge rules and the
settings in "What actually gates what" were re-read on 2026-12-08. When you add or change a workflow,
update its row here.

Related pages: [Release process](release-process.md) (how a tag becomes a release),
[Developer guide](developer-guide.md) ("How CI runs the suite": the six-shard `unit` job), and the
[release verdict design](release-verdict-design.md) (what the release gate requires and what is
still report-only).

## What actually gates what (works today)

- **A change reaches `main` only after `ci-ok` passed on it.** `main` has no classic branch
  protection; two rulesets apply (GitHub API, `repos/MSKazemi/novafabric/rules/branches/main`,
  read 2026-12-08). "main: no force-push or deletion" holds the `non_fast_forward` and `deletion`
  rules. "main: ci-ok required" (since 2026-12-06) requires the `ci-ok` check from GitHub Actions
  on the commit, and has no bypass actors. It does not require the branch to be up to date with
  `main`. A pull request cannot be merged until `ci-ok` passed on its head, and a direct push to
  `main` is refused unless that exact commit already passed `ci-ok`. Every job of `ci.yml` is rolled
  into `ci-ok`. The jobs of other workflows are not required checks: they can turn a pull request
  red, and GitHub still allows the merge (finding 6: path-filtered workflows cannot simply be
  required). Part of what some of them check is also in the unit suite, so it does block:
  - **blocks through `ci-ok`:** the Python license policy
    (`tests/packaging_metadata/test_license_policy.py`, the same gate over the same install as
    `license-policy.yml`) and the documentation link check (`tests/docs/test_doc_links.py`)
    (finding 2 lists test files that other workflows share with the unit shards);
  - **does not block**, for example: `pip-audit` and `npm-audit` advisories, CodeQL, and what only
    Collector CI runs (govulncheck, the Go license check).
- **`ci-ok` is the one required check.** The last job of `ci.yml` needs every other job there,
  runs even when one of them failed (`if: always()`), and fails unless each concluded `success` or
  `skipped`; a `failure` or `cancelled` job fails it. A ruleset names required checks by job name,
  and `ci.yml`'s job list changes, so requiring only `ci-ok` keeps that setting stable. The rule
  binds the maintainer too: there is no admin bypass, because automation that merges with the
  maintainer's token would otherwise bypass it silently. To land an emergency fix without CI, a
  maintainer disables the ruleset in the repository settings and enables it again afterwards; how
  to record and undo that is in [Emergency override of the main ruleset](#emergency-override-of-the-main-ruleset).
- **No approving review is required.** Neither ruleset requires a pull request or a review, and
  `.github/CODEOWNERS` requests a review without enforcing it. The repository has one maintainer
  ([MAINTAINERS](../MAINTAINERS.md)) and GitHub does not let an author approve their own pull request,
  so requiring one approval today would block the maintainer's own changes. Changing this needs an
  [RFC](governance/rfc-process.md).
- **A release is blocked by the checks of eight workflows (experimental).**
  Every tag-triggered workflow (`release.yml`, `publish-pypi.yml`, `release-image.yml`,
  `publish-chart.yml`) first calls `require-green-ci.yml`. That job requires `ci.yml`,
  `collector-ci.yml`, `pip-audit.yml`, `npm-audit.yml`, `license-policy.yml`,
  `metadata_store_security_gate.yml`, `release-image.yml` (scan-only) and `helm-kind.yml`
  to have passed on the tagged commit, in a run on `main` started before the tag and at most 24 hours old
  ([release process](release-process.md#what-the-release-gate-requires-experimental)). The GitHub
  Release, image and chart workflows then also wait for `publish-pypi.yml` to have run the wheel
  it built for the tag. A
  manual `release-image.yml` run from a branch publishes nothing and needs `ci.yml` only. The wider
  verdict (owner authorization, promotion state) is still report-only:
  `release-verdict-dry-run.yml`, dispatched from `main` with a tag, prints it and blocks nothing.
  See [release verdict design](release-verdict-design.md).
- **Release tags `v*` are immutable.** The "release tags are immutable" ruleset blocks
  force-pushing, deleting or updating them.
- **The workflow token defaults to read-only.** The repository default is
  `default_workflow_permissions: read`. Every workflow also declares its own `permissions:`.
- **Every job runs only in the public repository** (`if: github.repository ==
  'MSKazemi/novafabric'`, enforced by `tests/docs/test_workflows_run_only_on_the_public_repo.py`).
  It runs on the pinned `ubuntu-24.04` image, never `ubuntu-latest`
  (`tests/docs/test_workflow_runner_images_are_pinned.py`). A mirror that carries the same workflow
  files therefore skips every job: nothing there tests, builds or publishes from them.

## Check states at the merge gate (works today)

A **mandatory** check is a job of `ci.yml`; `ci-ok` stands for all of them. GitHub accepts
`success`, `skipped` and `neutral` for a required check
([troubleshooting required status checks](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/collaborating-on-repositories-with-code-quality-features/troubleshooting-required-status-checks)),
which decides the cases below.

| State | When | What happens |
|---|---|---|
| Applicable | Every `ci.yml` job, on every pull request to `main`. Nothing is selected by changed files: a docs-only or dependency-update pull request runs them all | The job must conclude `success` |
| Not applicable | No `ci.yml` job is. A path-filtered workflow whose paths did not change is, and none of those is mandatory | It does not start, reports nothing and blocks nothing |
| Failed | A mandatory job concluded `failure` or `cancelled` | `ci-ok` fails and the merge is blocked |
| Missing | `ci-ok` never reported on the commit: the run did not start (a `[skip ci]` commit message, a first-time contributor's run waiting for approval, a disabled workflow), or only a manual run exists | The check stays pending and the merge is blocked |
| Unexpectedly skipped | A mandatory job concluded `skipped` although nothing it needs failed | `ci-ok` and GitHub both count it as passed. It is prevented by construction: `tests/docs/test_merge_gate_contract.py` refuses a job condition that could skip a `ci.yml` job, and `continue-on-error` |

**One case fails open.** Every job, `ci-ok` included, runs only when `github.repository` is
`MSKazemi/novafabric`. If the repository were renamed or transferred without updating those
conditions, every job would be skipped, and a skipped required check passes. A rename or transfer
must update them without a window in which no job runs.

## Dependency audits (works today)

`pip-audit.yml` and `npm-audit.yml` report on **every** pull request to `main`, as
`pip-audit (locked deps)` and `npm-audit-ok`. Neither is a required check yet: requiring them is
**planned** ([RFC-0002](rfcs/RFC-0002-required-checks-and-review.md), a ruleset setting).

A `pip-audit` report that lists no dependency, or that skipped one (`skip_reason`, for example a
version that is not on PyPI), fails the gate *(works today)*. A waiver does not cover it.

| Run | Audits? |
|---|---|
| Pull request that changes a dependency manifest or lockfile of that ecosystem, or the audit itself (waiver file, gate script, workflow, `scripts/audit_scope.py`) | Yes |
| Any other pull request | No: the job concludes `success` and prints why |
| Push to `main`, daily schedule, manual run | Yes, always (`npm-audit.yml` starts on a push only when an npm lockfile, the waivers, the gate script or the workflow changed) |

The decision is made inside each job by `scripts/audit_scope.py`, from the files the pull
request's merge commit changes on top of its base. A manifest or lockfile is `pyproject.toml`,
`uv.lock` or a `*requirements*.txt` / `.in` file for Python, and `package.json`,
`package-lock.json`, `npm-shrinkwrap.json` or `.npmrc` for npm, in any directory. If the changed
files cannot be listed, the job fails. A green pull-request run that did not audit says nothing
about advisories: the daily run covers `main`, and the waiver files still expire on their dates.

`npm-audit-ok` needs the five `npm-audit` jobs, runs even when one failed, and fails unless the
matrix concluded `success`.

## Scheduled checks and their owner (works today)

A scheduled run fails when nobody is looking, so every scheduled workflow has a named owner and a
first action. The owner of every one of them is the project's maintainer
([MAINTAINERS](../MAINTAINERS.md)); there is one, so there is no second rota. A new scheduled
workflow must get a row here before it merges
(`tests/docs/test_scheduled_checks_have_an_owner.py`).

A red scheduled run of any workflow below, except OpenSSF Scorecard, opens or updates one issue
labelled `scheduled-failure` (`scheduled-run-alerts.yml`), and the next green scheduled run closes
it. Times are UTC and are when GitHub is asked to start the run; GitHub often starts it hours later.

| Workflow | Runs | What a red run means, and the first action |
|---|---|---|
| `pip-audit.yml` | daily 06:30 | An advisory in the locked Python dependencies, or an expired waiver in `.pip-audit-waivers.toml`: upgrade, or add a dated waiver with its exposure analysis |
| `npm-audit.yml` | daily 06:45 | The same for the npm trees and `.npm-audit-waivers.toml` |
| `license-policy.yml` | Tuesdays 07:00 | A dependency's license changed or cannot be resolved: decide its tier (ADR-0024) before the next release |
| `scorecard.yml` | Mondays 06:30 | Informational only and not alerted: read the report; a red run is often an outage of the action's image |
| `verify-release.yml` | daily 06:41 | A published channel is missing or differs from the release: follow "When a channel is missing or wrong" in the [release process](release-process.md) |
| `nightly-scale-gates.yml` | daily 03:00 | A scale or concurrency gate failed: compare with the last green run before calling it noise |
| `backup-restore-drill.yml` | daily 03:30 | A backup could not be restored or verified: treat as data-safety, do not release until it passes |
| `helm-kind.yml` | daily 03:41 | The chart no longer installs on a fresh cluster: check the chart and the pinned image |
| `compose-services.yml` | Mondays 04:30 | The Compose services no longer start or answer: check the pinned images first |
| `optional-integrations.yml` | Wednesdays 05:17 | A real third-party library changed under an integration: pin or adapt, and say so in the integration's page |
| `capture-action.yml` | Mondays 06:00 | The capture GitHub Action no longer captures with the released package |

A waiver is the only way a blocking audit finding stays open: it is a reviewed file in the
repository, it carries a justification and a last valid day, and an expired one fails the run.

## Emergency override of the main ruleset

This is a manual procedure that works today; no workflow performs or checks it. Rulesets are a
repository setting, so only the repository owner and people with administrator permission on the
repository can change them ([MAINTAINERS](../MAINTAINERS.md) lists one maintainer). The rulesets
themselves are not stored in the repository: the settings to restore are the ones described in
"What actually gates what" above.

- **`bypass_actors` stays empty.** The override is a temporary edit of the ruleset itself, never a
  standing bypass: "main: ci-ok required" has no bypass actors before an override and has none after
  it. Do not add an actor to make an override easier; disable the ruleset, land the fix, enable it
  again.
- **Every change is recorded.** GitHub keeps the change history of a ruleset in the repository
  settings and the repository audit log. In addition, whoever overrides adds a dated line to the
  override log below, or, when the fix goes through a pull request, states in that pull request what
  was disabled, why, and when it was enabled again. Nothing enforces this; reviewing it is manual.
  A proposal to record each override in an issue is D5 of
  [RFC-0002](rfcs/RFC-0002-required-checks-and-review.md), which is not accepted.
- **How to restore it.** Set the ruleset's enforcement back to active, then verify three things:
  the rule list from `repos/MSKazemi/novafabric/rules/branches/main` again contains the required
  check `ci-ok` from GitHub Actions and the `non_fast_forward` and `deletion` rules; `bypass_actors`
  of "main: ci-ok required" is still empty; and a test on a throwaway branch behaves: push one
  trivial commit to a new branch, open a pull request from it into `main`, and confirm `ci-ok`
  reports on it and that merging is blocked until it passes. Then close the pull request and delete
  the branch. Do not test by pushing to `main`.

### Override log

| Date | What was disabled | Why | Enabled again |
|---|---|---|---|
| none recorded | | | |

## Workflow matrix

Abbreviations: **PR** = `pull_request` to `main` unless noted, **push** = push to `main`,
**sched** = `schedule`, **manual** = `workflow_dispatch`, *(paths)* = only when listed paths change.
**Pinned** means every third-party `uses:` names a full 40-hex commit SHA with a `# vX.Y.Z` comment.
Every workflow passes that check today. **Runner** is `ubuntu-24.04` for every job. The timeouts
listed are the values after this change.

| Workflow | Trigger | Jobs | What it gates | Timeout (min) | Permissions | Pinned | Required |
|---|---|---|---|---|---|---|---|
| `ci.yml` | PR, push, manual | `lint`, `unit` ×6 shards, `coverage`, `typecheck`, `golden-capsule`, `seal-latency-gate`, `capture-overhead-gate`, `web`, `browser-gates`, `integration`, `sdk-ts`, `ci-ok` | Lockfile sync, ruff, CLI smoke, dashboard API contract version against the previous release tag (`scripts/check_api_contract.py`; `lint` checks out full history for it), the whole pytest suite (90% coverage floor, shard partition), mypy strict, wheel-installed EvidenceLab, replay oracles and MCP evidence-server conformance, seal median latency, capture p95, Astro site build and vitest, the real-browser gates (see below), Postgres integration tier, the bubblewrap hermetic-replay tests and the other real-bubblewrap tests (`-m bwrap_e2e`: server replay, project maskers, native transports, planted links), with `strace` installed, as root on the Ubuntu 24.04 runner (a skip fails), TypeScript SDK (tsc, vitest, OpenAPI type drift, ESM/CJS consumption); `ci-ok` fails unless every other job succeeded or was skipped | 10 / 30 / 15 / 15 / 20 / 5 / 10 / 10 / 20 / 20 / 10 / 5 | `contents: read` | yes | **release gate** (via `require-green-ci.yml`); `ci-ok` is **required** to merge (see above) |
| `collector-ci.yml` | PR *(paths)*, push *(paths)*, manual | `Lint`, `Vulnerability Scan`, `Unit Tests`, `Spec Corpus Validation`, `Build Artifacts`, `Security Scan` | Go collector: vet and a spool lock-primitive ban, govulncheck (blocking), `go test -race`, event-envelope corpus fields, binary build, `--help` smoke tests (blocking) plus the OCB distribution build and smoke test, licence allowlist (blocking, `go-licenses check`) | 10 / 10 / 15 / 5 / 20 / 15 (**added**) | `contents: read` | yes | no |
| `metadata_store_security_gate.yml` | PR *(paths)*, push *(paths)*, manual | `MetadataStore Security Gate` | ruff, mypy on `metadata_store/`, two RLS grep invariants, metadata-store tests (85% floor), SET LOCAL kill proof | 20 (**added**) | `contents: read` | yes | no |
| `mcp-conformance.yml` | PR *(paths)*, push *(paths)* | `conformance`, `inspector-smoke` | MCP conformance vectors, Server Card validation, MCP proxy tests; the evidence server driven by the pinned MCP Inspector CLI with no network (#245) | 10 / 15 | `contents: read` | yes | no |
| `dashboard.yml` | PR *(paths)*, push *(paths)* | `dashboard` | `packages/nova-dashboard`: type check, unit tests, build | 10 | `contents: read` | yes | no |
| `airgap-bundle.yml` | PR *(paths)*, manual | `core-bundle` (amd64 and arm64, native runners) | Builds a signed air-gap bundle of the core install per architecture, verifies it with the bundled standard-library verifier, checks that it fails closed on a tampered or wrongly keyed bundle, and installs and runs `nova` from it with no network | 40 | `contents: read` | yes | no |
| `helm-kind.yml` | push to `main` *(paths)*, PR *(paths)*, sched (daily), manual, called by `publish-chart.yml` | `helm-smoke` | Installs the Helm chart into a throwaway Kind cluster, smokes the API with and without the token, then upgrades and rolls back; then installs the newest published chart and image, upgrades them to the tree's and rolls back (skipped with a warning after a schema change). Its run on `main` is also [release gate](release-process.md#what-the-release-gate-requires-experimental) evidence | 40 | `contents: read` | yes | no |
| `docs.yml` | PR, push, manual | `links` | Every relative link in a public doc resolves; decisions index is current | 5 | `contents: read` | yes | no |
| `capture-action.yml` | PR, push, sched (Mon), manual | `success-path`, `failure-path`, `artifact-survives-failure` | The repository's composite capture action: a passing and a crashing workload are both captured, and the capsule survives a failed step | 10 / 10 / 5 | `contents: read` | yes | no |
| `pip-audit.yml` | PR, push, sched (daily 06:30 UTC), manual | `audit` | Locked Python dependencies: HIGH/CRITICAL advisories, with expiring waivers. A pull request is audited only when it changes a [dependency manifest or lockfile](#dependency-audits-works-today) | 15 | `contents: read` | yes | no |
| `npm-audit.yml` | PR, push *(paths)*, sched (daily 06:45 UTC), manual | `audit` ×5 trees, `npm-audit-ok` | The five npm lockfiles (three product trees, the TypeScript example and the CI-only Inspector pin): severity and waiver gate. A pull request is audited only when it changes a [dependency manifest or lockfile](#dependency-audits-works-today); `npm-audit-ok` fails unless every tree's job succeeded | 10 / 5 | `contents: read` | yes | no |
| `license-policy.yml` | PR, push, sched (Tue), manual | `license-policy` | Python dependency licences against the Tier A/B/C policy | 15 | `contents: read` | yes | no |
| `nightly-scale-gates.yml` | sched (daily 03:00 UTC), manual | `postgres-scale`, `object-store-scale`, `dashboard-scale`, `synthetic-workload` | Postgres and testcontainers tiers, S3-compatible object-store concurrency and WORM tier (SeaweedFS), 100K-row dashboard p95, 250-run seeded synthetic workload checked by its oracle ([synthetic workload](ops/synthetic-workload.md)) | 40 / 45 / 20 / 20 | `contents: read` | yes | no |
| `backup-restore-drill.yml` | PR *(paths)*, sched (daily 03:30 UTC), manual | `drill`, `upgrade` | `scripts/backup_restore_drill.py` through the real CLI on a throwaway host: back up, wipe, restore, then byte-identical capsules, `nova validate`, `nova verify --ca-bundle` with no private key, a tampered set and a non-empty home refused. `drill`: this tree's wheel on both sides; `upgrade`: the newest PyPI release (or the `from_version` input) backs up, this tree's wheel restores ([runbook §1.8](ops/backup-restore.md#18-restore-drill--rehearse-a-single-host-recovery)) | 20 / 25 | `contents: read` | yes | no |
| `compose-services.yml` | PR *(paths)*, push *(paths)*, sched (weekly, Mon 04:30 UTC), manual | `smoke`, `nova` | `smoke`: `scripts/compose_services_smoke.py` starts the source Compose stack's optional services (the `prod` and `age` profiles: ClickHouse, NATS, Kafka, PgBouncer, JanusGraph, Apache AGE, beside PostgreSQL) under a project of its own, with secrets from `compose_bootstrap.py`. Checks each container is healthy and hardened as declared (all capabilities dropped bar a fixed allowance, `no-new-privileges`, read-only root except Kafka, ports on 127.0.0.1 only, PostgreSQL on the internal network only, each published port answering its protocol), that PgBouncer refuses a wrong password, that data in PostgreSQL, ClickHouse, AGE and Kafka survives removing and recreating the containers, and that no secret or permission error reaches the logs. NATS and JanusGraph: health and reachability only. `nova`: `scripts/compose_nova_smoke.py` builds the image from the tree with `make dev-up` and starts PostgreSQL and `nova`, first in dashboard mode, then in server mode. Checks health, hardening and the loopback-only port, that `/livez` and `/readyz` answer 200, that the printed token is the running mode's and any other is refused, that a run recorded in the container is listed; then `nova backup create --profile pg` and `nova restore` into a second, empty PostgreSQL | 45 / 45 | `contents: read` | yes | no |
| `scorecard.yml` | push, sched (Mon), `branch_protection_rule` | `Scorecard analysis` | Nothing: an OpenSSF Scorecard report, uploaded as SARIF to code scanning | 15 (**added**) | workflow: `contents: read` (**was `read-all`**); job: `security-events: write`, `id-token: write`, `contents: read`, `actions: read` | yes | no |
| `cla.yml` | `pull_request_target`, `issue_comment` | `cla` | CLA signature status on human pull requests | 5 (**added**) | workflow: `{}`; job: `actions`, `contents`, `pull-requests`, `statuses` write (what the CLA action needs) | yes | no |
| `release-toolchain.yml` | PR *(paths)*, push *(paths)*, manual | `image-toolchain`, `chart-toolchain`, `image-gate` | Rehearses the image build/sign toolchain and the Helm chart lint/package without publishing, and validates seven chart renders with kubeconform (strict, Kubernetes 1.37.0 schemas); `image-gate` runs the release scan gate, evidence check and promotion on fixtures and two local registries | 30 / 10 / 20 | `contents: read` | yes | no |
| `require-green-ci.yml` | `workflow_call` | `ci-green` → `wheel-smoke` | Fails unless every mandatory release check passed on the tagged SHA, on `main`, before the tag, within 24 hours (`ci.yml` only for a run that publishes nothing). Then, except for `publish-pypi.yml`, waits until that workflow's smoke of the wheel built for the same tag and SHA succeeded | 110 / 45 | `actions: read`, `contents: read` | yes | called by every release workflow |
| `release-verdict-dry-run.yml` | manual (`tag` input) | `verdict` | Nothing; report only. Reads the tag's commit, its `main` ancestry and package version from the API, then the runs and jobs of every implemented check in the wider release manifest on that commit, and prints the verdict with one line per check (also to the job summary). A check still running or without a usable run is reported `PENDING`. Runs only when dispatched from `main`. Exits 0 whatever the verdict; exits 2 when the facts cannot be read | 10 | `actions: read`, `contents: read` | yes | no |
| `release.yml` | tag `v*` | `ci-green` → `github-release` | Creates the GitHub Release from `docs/releases/<tag>.md` | 5 | workflow `contents: read`; job `contents: write` | yes | release |
| `publish-pypi.yml` | tag `v*`, manual | `ci-green` → `build` → `smoke` → `publish` | Build, twine check, SBOM, SLSA provenance; installs the built wheel in a clean venv and runs it; PyPI trusted publishing (`pypi` environment) | 10 / 10 / 10 | workflow `contents: read`; `build` `id-token: write`, `attestations: write`; `smoke` `contents: read`; `publish` `id-token: write` | yes | release |
| `release-image.yml` | tag `v*`, push to `main` *(paths)* (scan-only), manual | `ci-green` → `image` | Multi-arch candidate in a job-local registry, trivy CRITICAL gate per platform, then (on a `v*` tag ref only, in the `release` environment) copy by digest to GHCR (and Docker Hub when a token is set), cosign signature, provenance, release tags; a run on any other ref is scan-only | 60 | workflow `contents: read`; job `packages`, `id-token`, `attestations` write | yes | release |
| `publish-chart.yml` | tag `v*`, manual | `ci-green` → `kind` (calls `helm-kind.yml`) → `chart` | Pushes only after the Kind lifecycle passed on the chart packaged at the release version. Helm lint, package, push to GHCR OCI (`release` environment). Never overwrites a published version: it pulls the version first, pushes only when the registry answers "not found", skips the push when the published chart has the same files, and fails on other files or any other registry error | 10 | workflow `contents: read`; job `packages: write` | yes | release |
| `scheduled-run-alerts.yml` | `workflow_run` (completed) of every scheduled workflow except Scorecard | `alert` | Nothing: when a **scheduled** run fails, times out or fails to start (`startup_failure`), opens one issue per workflow ("Scheduled workflow failing: <name>", label `scheduled-failure`) or comments on the open one; the next successful scheduled run closes it. Alerts for the same workflow and the same `main` commit run one at a time; overlapping alerts at different commits may both open an issue, so after opening one it closes any newer duplicate in favour of the oldest. Other events and conclusions are ignored. Opening an issue is exercised (#509, opened on the nightly scale gate's failure of 2026-12-05); closing one on a later success has not been observed (#509 was closed by hand) | 5 | workflow `{}`; job `issues: write` | yes | no |
| `release-publish-alerts.yml` | `workflow_run` (completed) of `Publish container image`, `Publish Helm chart`, `Publish to PyPI` and `Release` | `alert` | Nothing: when one of those four fails, times out or fails to start on a **tag push** (`v*`), opens one issue per workflow and tag ("Release publish failed: <name> <tag>", label `release-publish-failure`) or comments on the open one; it never closes one, because repairing a half-published release is a human decision (`docs/release-process.md`, "When a channel is missing or wrong"). Manual runs, schedules and pull requests are ignored. Added after v0.111.0 shipped with its chart push failed and no alert (#221). **Experimental: it has not yet run on a real failure.** Opening and de-duplicating are exercised against a stub `gh` in `tests/docs/test_release_publish_alerts.py` | 5 | workflow `{}`; job `issues: write` | yes | no |
| `verify-release.yml` | sched (daily), manual | `check` → `smoke`; `check` → `compose` → `compose-smoke`; then `sign` → `attach` | Nothing; it checks a release after publication. `check` takes the `version` input or the latest GitHub Release and the commit its tag points at, and, from a clean runner, checks PyPI (one wheel and one sdist, none yanked, SHA-256 equal to PyPI's, attestation from `publish-pypi.yml` for that tag and commit), the GHCR image (tag digest, cosign signature and attestation from the image workflow for that tag and commit) and the Helm OCI chart (`version`/`appVersion`, every file equal to the chart in the tagged source, and the project image it renders is the image checked). It runs none of the downloaded code, writes `release-manifest.json` from the downloaded files and re-verifies it; a manifest already attached must verify, and the files must verify against it. `smoke`, with no token, installs the checked wheel (wheels only) and runs the checked image (`nova --version`). `compose` builds the Compose bundle from the tagged source, pinned to the checked image digest; `compose-smoke`, with no token, deploys a bundle not attached yet with `scripts/compose_bundle_smoke.py`, then upgrades to it from the newest earlier release's bundle (fetched and signature-checked by `compose`), rolls back and restores the pre-upgrade `pg_dump` backup into a fresh PostgreSQL volume (`--upgrade-from`). `sign` signs the manifest, and the bundle only after `compose-smoke` passed, keyless with cosign; `attach` uploads them and their Sigstore bundles to the GitHub Release without replacing any asset. The daily run attaches when nothing is attached yet; a manual run only when `attach` is set, and only from `main`. A missing or wrong channel fails the run, and the scheduled alert opens an issue. Experimental: its first run attached the signed manifest of v0.109.0 (2026-12-05) | 30 / 15 / 10 / 45 / 10 / 5 | workflow `{}`; `check` `contents: read`, `attestations: read`; `smoke` `{}`; `compose` `contents: read`; `compose-smoke` `{}`; `sign` `id-token: write`; `attach` `contents: write` | yes | no |
| `optional-integrations.yml` | sched (weekly, Wed 05:17 UTC), manual | `real-library` ×10 (`ray`, `ray-train`, `mlflow`, `mlflow-sync`, `mlflow-lookup`, `smolagents`, `smolagents-example`, `inspect`, `pydantic-ai`, `mcp`) | **Experimental.** Nothing is gated. Installs the latest stable MLflow, smolagents, Pydantic AI or MCP SDK, or a pinned Ray or `inspect-ai`, over the locked environment and runs only the tests that need the real library. A skip, or a run that selects no test, fails the job | 20 | `contents: read` | yes | no |
| `airflow-live.yml` | PR *(paths)*, manual | `live-check` | **Experimental.** It passed on GitHub on 2026-12-24. Nothing is gated. Runs `integrations/airflow/live/check.py`: the operators and the example DAG on a real Airflow and a local MLflow server, only when `integrations/airflow/`, `examples/airflow-dag/`, `integrations/mlflow/live/nova_side.py` or the workflow changes. A change of NovaFabric itself does not start it | 45 | `contents: read` | yes | no |
| `ansible.yml` | PR *(paths)*, push *(paths)*, manual | `lint` | The single-host Ansible role in `deploy/ansible/`: `ansible-playbook --syntax-check` on `site.yml`, `restore.yml` and `uninstall.yml`, and `ansible-lint --offline --strict` (production profile). Static only: nothing is installed on a host, so it does not prove that a re-run changes nothing. ansible-core and ansible-lint (GPL-3.0) run as external tools through `uvx`; they are not in `uv.lock` and not shipped | 10 | `contents: read` | yes | no |
| `ansible-idempotence.yml` | manual | `idempotence` | **Experimental, manual only (#235); it passed on its fifth attempt (four earlier ones stopped in container setup or in the role, all fixed); one passing run, so it stays manual.** Applies `site.yml` of the single-host Ansible role twice to a systemd container (`deploy/ansible/ci/idempotence.sh`) and fails unless the second run's recap shows `changed=0`, `failed=0` and `unreachable=0` (experimental: it also fails unless a planted marker, the server token, `secrets.env` and the service PID are unchanged and `/readyz` answers; the base image is an `image` input, Ubuntu 24.04 by default; the script checked Ubuntu 24.04 and Debian 13 on 2026-12-18 on test VMs, installing 0.111.0). ansible-core (GPL-3.0) runs as an external tool through `uvx`; it is not in `uv.lock` and not shipped | 20 | `contents: read` | yes | no |
| `iac-validate.yml` | PR *(paths)*, push *(paths)*, manual | `validate` | OpenTofu templates under `deploy/iac/` (experimental), offline: `tofu fmt -check`, `tofu init -backend=false` and `tofu validate` for the provider-neutral module and the AWS and GCP examples, then the module's plan-only `tofu test` contract tests and the examples' `tofu test` against mock providers (the real provider is never started). No cloud credentials, secrets or OIDC token; nothing is applied to a real provider or deployed | 15 | `contents: read` | yes | no |

The `ci-green` jobs in the four release workflows are reusable-workflow calls. GitHub does not allow
`timeout-minutes` on such a call; the 110-minute cap lives in the called job.

**Toolchain versions.** Go is pinned exactly (`GO_VERSION: "1.27.5"` in `collector-ci.yml`) and so
is Helm (`v3.22.1`, the same in every workflow that installs it; a test keeps them equal). Python is pinned to a minor version (`"3.12"`): the patch level floats with the
runner's tool cache (3.12.16 on 2026-11-27). Node is `"22"` with `check-latest: true`, so it floats
on purpose, to pick up security releases. `uv` is pinned exactly: every `setup-uv` step sets
`version: "0.14.0"`, the release the image's `uv` stage uses (see Pinned build inputs below).
Python dependencies come from `uv.lock`. Most jobs install with
`uv sync --frozen`, and `lint` checks with `uv lock --check` that the lock matches `pyproject.toml`.

**The real-browser gates (`browser-gates` in `ci.yml`, works today).** The job builds `ui/dashboard`,
serves the build with `astro preview` and runs the specs listed in
`ui/dashboard/playwright.gates.config.ts` in Chromium (Playwright) against mocked API responses: DOM,
JS heap, DOM-node and listener budgets at 100,000 runs / 5,000 events
(`ui/dashboard/browser-budget.json`), no false verified or computed status, keyboard-only journeys
(connect, run, Events, Integrity, Diff) with visible focus and focus return, axe scans (serious and
critical findings) of the site and the dashboard views, the Runs list's truncation and error states,
the shell's boot, navigation and shortcuts, the sidebar's layout (no truncated label, the hover
shortcut hint never over a badge, shown on hover and keyboard focus), first-run onboarding, read-only alert and incident triage, the
Integrity view's per-check list, the aligned diff, the per-view error fallback, the Compliance hub's
groups and `?sub=` links, the connect screen, chart PNG/SVG export, command-palette run selection,
the static showcase pages, the run stream's reconnect backoff and its refusal on HTTP 403: every spec under
`ui/dashboard/tests/e2e/`, 126 tests (about 5 minutes on one worker; the job uses Playwright's
default worker count). Each browser test
first asserts that its view rendered, so an error fallback or a loading state cannot pass. The job
then installs `novafabric[serve]` (`uv sync --frozen --no-dev --extra serve`), builds with
`npm run build:dashboard` so the package serves this commit's bundle, and runs the live smoke
(`ui/dashboard/tests/live/*.spec.ts`: the serve smoke spec plus the Trust Center export-and-verify spec, 12 tests, about a minute) against a real
`nova serve --experimental` over a throwaway home; `NOVA_E2E_REQUIRED=1` makes a missing
interpreter fail the step instead of skipping it. The server's output, with every `token=` and
`ticket=` value redacted, lands in the artifact as `live/nova-serve.log`. The vitest
`ui/dashboard/tests/unit/browser-gate-spec-list.test.ts` (run by the `web` job) fails when a spec in
`tests/e2e/` is neither listed in the gate config nor excluded there with a reason. Measurements go to the job summary and the
`dashboard-browser-budget` artifact. Until 2026-12-03 this job lived in its own path-filtered
workflow and gated no release; it now runs on every pull request and push like the rest of `ci.yml`,
so a red browser gate blocks a release through `require-green-ci.yml`.

The `golden-capsule` job uploads a `golden-capsule` artifact, kept for 7 days. It holds only
synthetic output, from an allowlist of paths, for both profiles (`zero-key` and
`signed-offline --require-verified`):
- the harness report `evidence-lab-report.json`, which also holds the result of the check that no
  written file holds a planted, made-up key;
- the structural `diff.json`;
- the negative verifier cases under `negative/`;
- each variant's own `nova verify --json` result: `unsafe/verify.json` and `corrected/verify.json`.
  Under `signed-offline` these list the verifier's checks (signature, CA chain, local log,
  binding) with `identity_trust: local-ca-pinned`. Under `zero-key` the capsule is unsealed by
  design, and the result records `valid: false` and `identity_trust: none`.

The outcome of the replay-fidelity and compatibility tests is a second, separate artifact in the
same job, `golden-capsule-oracle-verdict` (also 7 days; works today). It holds one file,
`oracle-verdict.txt`: pytest's count line (`N passed, ...`) and one
`FAILED`/`ERROR`/`SKIPPED`/`XFAIL`/`XPASS` line per test that did not pass, each cut to 300
characters, at most 200 lines. Tracebacks and captured output stay in the job log. If pytest never
ran, the file says so. It is not a member of `golden-capsule`, because the release receipt check
reads that artifact's exact member list.

Capsule trees, signing keys and the runner's home are not uploaded. The step "Every variant's
verifier result was written" fails the job when the walkthrough passes but a `verify.json` is
missing. The upload itself still runs after a failure, so a red run keeps whatever was written.
`tests/docs/test_golden_capsule_ci_artifacts.py` pins both artifacts and runs both checks.

To reproduce the job's checks on your own machine, build the wheel and install it into a clean
virtual environment (`uv build --wheel`, then `uv pip install` it with the versions from
`uv.lock`, plus `openai pytest pytest-timeout pyyaml mcp boto3 ollama openai-agents
langchain-core langgraph google-adk`), then run
`python examples/evidence_lab/run.py --scenario service-incident-v1 --profile signed-offline
--require-verified --output-dir <dir>` and
`pytest -o pythonpath=tests -o addopts="" tests/replay/fidelity tests/test_golden_capsule_compat.py
tests/evidence/test_ray_attempts_golden.py`
with that venv's interpreter. The workflow's steps are the exact recipe. This is a local
reproduction of a source-commit build, not of the wheel `publish-pypi.yml` uploads. What this
artifact does not show: default prompt and response privacy (#225 acceptance criterion 2) is
planned and untested here.

## Pinned build inputs (works today)

Issue #220. `tests/docs/test_build_inputs_are_pinned.py` checks every file the public git tracks
and fails when one of these comes back:

| Input | Where | How it is pinned | How it is bumped |
|---|---|---|---|
| Third-party actions | every `.github/workflows/*.yml` and `.github/actions/*/action.yml` | Full 40-hex commit SHA plus a `# vX.Y.Z` comment; a `docker://` action needs an image digest | Dependabot `github-actions` entry (directories `/` and `/.github/actions/*`), weekly, grouped. It rewrites the SHA and the comment together |
| Base images | `deploy/docker/Dockerfile` (`python:3.12-slim`) | Tag and `@sha256:` digest | Dependabot `docker` entry for `/deploy/docker`; patch updates only for `python` |
| `uv` in the image | `deploy/docker/Dockerfile`, stage `uv` | `ghcr.io/astral-sh/uv:0.14.0@sha256:63f07325…` (the multi-arch index) | Same Dependabot `docker` entry: it reads the `FROM … AS uv` line. A `COPY --from=<image>` would not be seen, so the guard requires a tag and digest there too |
| OPA binary in the image | `deploy/docker/Dockerfile`, `ARG OPA_VERSION`, `OPA_SHA256_AMD64`, `OPA_SHA256_ARM64` | Version plus the sha256 of each architecture's `opa_linux_<arch>_static`, checked with `sha256sum -c` before the binary is installed; `opa version` then runs in the build | By hand: set `OPA_VERSION`, then copy the two hashes from that release's `opa_linux_amd64_static.sha256` and `opa_linux_arm64_static.sha256` assets and compare them with the asset `digest` the GitHub API reports. Dependabot does not read `ARG` values |
| Helm in `helm-kind.yml` | `HELM_VERSION`, `HELM_SHA256` | Version plus sha256 of the tarball, `sha256sum -c` | By hand, from the `.sha256sum` file Helm publishes beside each tarball |
| kubeconform in `release-toolchain.yml` (`chart-toolchain`) | `KUBECONFORM_VERSION`, `KUBECONFORM_SHA256`; schema commit `SCHEMA_COMMIT` in `scripts/chart_schema_check.sh` | Version plus sha256 of the tarball, `sha256sum -c`; schemas read at a full commit SHA of `yannh/kubernetes-json-schema` | By hand, from the release's `CHECKSUMS` file; move the schema commit when moving `KUBERNETES_VERSION` |
| Go tools | `collector-ci.yml` | `go install …@vX.Y.Z`; the Go checksum database verifies the module | By hand (Dependabot does not read `go install` lines). The OCB `builder` version must equal `go.opentelemetry.io/collector/otelcol` in `collector/go.mod`; `TestBuilderConfigVersionsMatchGoMod` fails a Dependabot bump of `go.mod` (one `otel` group per OpenTelemetry release) until the builder pin and `collector/ocb/builder-config.yaml` follow; `make ocb-sync` (`scripts/ocb_sync.py`) rewrites both from `go.mod`, and `--check` lists the drift. Every file to bump: [collector reference](collector-reference.md#ocb-build-config) |
| `uvx` tools | `pip-audit.yml` (`pip-audit==2.10.1`), `publish-pypi.yml` (`twine==7.0.0`), `ansible.yml` (`ansible-core==2.22.0`, `ansible-lint==26.11.1`, through the job `env:` `ANSIBLE_CORE` / `ANSIBLE_LINT`, on a uv-provided Python 3.13) | `--from "<tool>==X.Y.Z"` (`--with` for a second package). The tool's own dependencies are resolved when the job runs, not locked | By hand |
| npm packages | `ci.yml`, `dashboard.yml` | `npm ci` against the committed `package-lock.json`; the Chromium build the `ci.yml` `browser-gates` job installs is the one that `@playwright/test` version names (`npx playwright install`) | Dependabot `npm` entries |
| Python packages | every `uv sync` | `uv.lock` | Dependabot `uv` entries |
| `uv` in CI | every `astral-sh/setup-uv` step in `.github/workflows/*.yml` and `.github/actions/capture/action.yml` | `version: "0.14.0"`, equal to the Dockerfile's `uv` stage tag | In the same pull request as the Dockerfile `uv` stage: Dependabot bumps that stage but does not read `setup-uv` inputs, so its uv pull request fails the guard until every `version:` matches. `python3 scripts/sync_uv_pins.py` rewrites every `setup-uv` `version:` under `.github/` (workflows and composite actions) to the stage's tag; `--check` lists the drift without writing. The capture action has no `uv-version` input: its callers get the same uv as CI |
| Service images | `services:` of `ci.yml` and `nightly-scale-gates.yml` (`postgres:16`) and `metadata_store_security_gate.yml` (`postgres:16-alpine`) | Tag plus the `@sha256:` digest of the multi-arch index (16.16 when pinned); the tag stays for readability and for the runner pairing in `test_workflow_runner_images_are_pinned.py` | By hand: `docker buildx imagetools inspect postgres:16` (read-only) prints the index `Digest:`; keep the major equal to the runner's client tools |
| `docker run` images | `nightly-scale-gates.yml` (`SEAWEEDFS_IMAGE`, `chrislusf/seaweedfs:4.48`) | Tag plus `@sha256:` digest, passed through the step `env:` | By hand, the same way |
| Build backend | `[build-system] requires` of `pyproject.toml`, `packages/nova_worm_conformance/pyproject.toml` and `examples/plugin-hook-reference/pyproject.toml` | `hatchling>=1.33.0,<2`: a floor at the release current when pinned and a bound below the next major | By hand. This is a range, not an exact pin, on purpose: `requires` ships in the sdist and binds everyone who builds from it, so an exact pin would force distribution packagers onto one hatchling release. The bound keeps a new major from changing `uv build` unannounced |
| OpenTofu in `iac-validate.yml` | `opentofu/setup-opentofu` `tofu_version` | Exact `X.Y.Z` (`1.13.11`); the action is pinned by SHA like every other | By hand, from the OpenTofu releases page. Dependabot does not read action inputs; its `terraform` entry bumps only the examples' provider constraints |

Rules the guard applies to downloads: a `curl` or `wget` of a non-loopback URL, in a workflow or
composite `run:` step, a Dockerfile `RUN`, a tracked shell script or the `Makefile`, must not be
piped into a shell, and the same step must verify it (`sha256sum -c`, `sha512sum -c`, `shasum -c`,
`cosign verify-blob` or `gh attestation verify`). A Dockerfile `ARG` named `*SHA256*` must default
to 64 hex characters, so the check cannot be emptied by accident.

Rules for container images and toolchains: a `setup-uv` step must set an exact `X.Y.Z`
`version:`, and every one must equal the Dockerfile's `uv` stage tag. A job's `services:` and
`container:` images need a tag and an `@sha256:` digest. So does the image a `docker run`,
`docker create` or `docker pull` in a `run:` step names by tag, written literally or as a lone
`$VAR` taken from the workflow, job or step `env:`. A name computed at run time (an image the job
built itself) is not judged. Every `[build-system] requires` entry of a tracked `pyproject.toml`
needs an `==` pin or an upper bound.

A justified exception goes in the test's `ALLOWED` map as `"<path>::<violation>"` with the reason.
An entry that no longer matches anything fails the test, so an exception cannot outlive its reason.

## Code scanning and secret scanning (works today)

Read from the GitHub API on 2026-11-27:

- **Secret scanning: on. Push protection: on.** Non-provider patterns and validity checks are off.
- **CodeQL: default setup, on since 2026-12-03** (GitHub API, `code-scanning/default-setup`, read
  2026-12-06): `state: configured`, the `default` query suite, for Actions, Go,
  JavaScript/TypeScript and Python. It is a repository setting, so no workflow file runs it.
  Scorecard also uploads SARIF.
- **No other SAST runs.** ruff selects `E`, `F`, `I` and `C4` only. The bandit-derived `S` rules
  are deferred in `pyproject.toml`, with 239 sites to review. Nothing scans Go code for
  security patterns beyond govulncheck, which covers known-vulnerable dependencies.
  Nothing lints the workflows themselves.

## Workflow security baseline (works today)

Every file in `.github/workflows/` follows rules 1 to 9 below, the release workflows
`release-image.yml` and `release-toolchain.yml` included.
`tests/docs/test_ci_workflow_hardening.py` reads every workflow file, so a new workflow is
checked from its first commit. Each rule also has a negative test showing that the check
catches a violation.

1. Every job that runs on a runner has a `timeout-minutes` between 1 and 120.
2. Every third-party `uses:` names a full commit SHA with a `# vX.Y.Z` comment.
3. Workflow-level `permissions:` is present and grants only `read` or `none`. A job that needs
   write access declares it on that job.
4. A `pull_request_target` workflow checks nothing out and has no `run:` step, and only
   `cla.yml` may use the event. Since 2 December 2026 GitHub blocks `pull_request_target` in
   public repositories unless an Actions event policy allows it. This repository has one policy,
   *pull_request_target: CLA workflow only* (**Settings → Actions → Policies**), which allows
   `issue_comment` and `pull_request_target` for `.github/workflows/cla.yml` alone. A new
   workflow on this event fails the test until it is added to both the policy and
   `PULL_REQUEST_TARGET_WORKFLOWS`. Without the policy, the CLA check fails at startup with
   "GitHub restricts `pull_request_target` on public repositories by default".
5. `setup-python` and `setup-uv` use the `requires-python` floor of `pyproject.toml` (`3.12`).
   `setup-node` uses the Node major from `ui/dashboard/package.json` `engines` (`22`).
6. Dependency caches are keyed on a lockfile: `package-lock.json` for `setup-node`, `go.sum`
   for `setup-go`, `uv.lock` for `setup-uv`, and `hashFiles(...)` for `actions/cache`.

Three more rules apply to every workflow:

7. A `concurrency:` group used by anything other than a pull request is keyed on the commit
   (`github.sha`) or the run (`github.run_id`). Only a pull request cancels its own older run,
   with `cancel-in-progress: ${{ github.event_name == 'pull_request' }}`. So every commit on
   `main` keeps its own result, and re-running an older commit's workflow does not cancel the
   newer commit's run. The expression must be exactly that one. Runs of the same commit still
   share a group: a push run and a manual run of one commit queue behind each other, and a
   third queued run replaces the one still pending.
8. Every `actions/checkout` sets `persist-credentials: false`. No workflow pushes with git
   (`release.yml` creates the release with `gh`, which reads `GH_TOKEN`), so no later step needs
   the token in `.git/config`.
9. No `run:` script interpolates `${{ github.event.* }}`, `${{ github.head_ref }}`,
   `${{ inputs.* }}` or `${{ secrets.* }}`. Such a value goes through the step's `env:` and
   is used as `"$VAR"`.

The guard also requires every workflow to have a row in the matrix above. `setup-uv`'s
`version: "0.14.0"` and the other pinned build inputs are checked by
`tests/docs/test_build_inputs_are_pinned.py` (see above).

## Findings

### Fixed in this change (release workflows: item 8)

1. **Nine jobs had no `timeout-minutes`**, so a hung job held a runner for GitHub's 360-minute
   default. These were the six `collector-ci.yml` jobs, `metadata_store_security_gate.yml`, `cla.yml`
   and `scorecard.yml`. Each now has a cap. The cap is sized from the slowest of its last 8 to 15
   green runs, with several times that as headroom; the measured value is in a comment beside each
   cap.
2. **`scorecard.yml` granted `permissions: read-all` at workflow level.** It now grants
   `contents: read`, like every other workflow. The job's own permissions are unchanged, and they
   replace the workflow-level ones, so the job keeps exactly the token it had. scorecard-action
   forbids only workflow-level *write* permissions when `publish_results` is on.
3. **A pull request that edited `collector-ci.yml` did not run it.** The `push` path filter listed
   the workflow file and the `pull_request` filter did not. Both list it now.
4. `tests/docs/test_ci_workflow_hardening.py` guards items 1 and 2. It first covered these four
   files; it now covers every workflow (see
   [Workflow security baseline](#workflow-security-baseline-works-today)).
5. **Superseded runs on `main` (2026-12-02).** Nine workflows that run on pushes to `main`, on a
   schedule or by hand used one concurrency group per branch with `cancel-in-progress: true`.
   A newer commit's run cancelled the older commit's run, and re-running an older commit's
   workflow cancelled the newer commit's run. They now use the same group as `ci.yml`: a pull
   request cancels its own older run, and every other run is grouped by its commit. These are
   `airgap-bundle.yml`, `capture-action.yml`, `dashboard.yml`, `dashboard-browser.yml`,
   `docs.yml`, `license-policy.yml`, `npm-audit.yml`, `pip-audit.yml` and `sdk-ts.yml` (since
   made a job of `ci.yml`).
   `collector-ci.yml`, `metadata_store_security_gate.yml` and `mcp-conformance.yml` had no group
   at all, so a superseded pull-request run kept going. They now have the same group.
6. **Checkouts no longer keep the job token (2026-12-02).** Every `actions/checkout` now sets
   `persist-credentials: false`, in `release-image.yml` and `release-toolchain.yml` too since the
   image scan gate (#218) landed. `publish-chart.yml` now passes the registry token to `helm registry login`
   through the step's `env:` and reads the user name from `$GITHUB_ACTOR`.
7. **Locked installs (2026-12-02).** `license-policy.yml`, `metadata_store_security_gate.yml` and
   `mcp-conformance.yml` now run `uv sync --frozen --all-extras`, like every other job, so they
   install exactly `uv.lock`. `mcp-conformance.yml` now sets Python `3.12` like every other job,
   instead of whichever interpreter uv found on the runner.
8. **Release workflows under rules 7 to 9 (#218).** `release-image.yml` uses the concurrency
   group `release-image-${{ github.ref }}-${{ github.sha }}` with `cancel-in-progress: false`. A
   `v*` tag cannot be moved, so runs of one tag still queue behind each other and a release is
   never cancelled between two tag moves.

### The OpenSSF Scorecard job is not failing chronically

Over the last 200 runs (up to 2026-11-27), Scorecard concluded `success` 189 times and `failure`
11 times. The failures have two upstream causes, and neither is a defect in this repository:

- **10 failures in a row on 2026-11-24, 11:06–18:47 UTC.** In each run, the step that pulls
  the action's container image from GHCR (the OpenSSF `scorecard-action` image, tag `v2.6.0`)
  failed three times with `manifest unknown`.
  The same action SHA (`23f22cd…`, v2.6.0) pulled that image successfully at 10:18 and again at
  21:35, and every run since has passed. So the image tag was briefly unresolvable on GHCR.
  scorecard-action's `action.yaml` names that image by its `v2.6.0` tag, not by digest. Pinning the action to a SHA
  therefore does not pin the image it runs, and a registry-side problem with that tag fails the job.
- **1 failure on 2026-10-22.** Scorecard exited with `internal error: ListCommits … githubv4.Query:
  Something went wrong while executing your query`. That was a transient GitHub GraphQL error.

Scorecard is informational: nothing depends on it, and no release waits for it. A future outage of
the same kind would also be red without meaning anything about this code. The 15-minute cap added
here bounds the action's pull-retry loop.

### Open findings: non-release workflows (not changed here)

These change what a job checks, how it installs, or a file another open pull request is editing,
so they are listed for review instead of fixed.

1. **Steps that could never fail in `collector-ci.yml`: fixed on 2026-12-03, except the coverage
   warning.**
   - The `Security Scan` job's non-blocking govulncheck step is removed. It duplicated the
     blocking `Vulnerability Scan` job (same tool, same version), which still runs it.
   - The licence step was `go-licenses report … || true` plus a ban-list grep, so a failed report
     passed. It is now a blocking `go-licenses check` with an allowlist (Apache-2.0, BSD-2-Clause,
     BSD-3-Clause, MIT, ISC): a licence outside it, or one go-licenses cannot classify, fails the
     job. Two prefixes are ignored: the collector module itself (Apache-2.0 through the
     repository `LICENSE`; `collector/` has no copy, so go-licenses reports it as Unknown) and the
     one accepted MPL-2.0 dependency, `github.com/hashicorp/go-version`.
   - In `Build Artifacts`, the `--help` smoke tests ended `| head -3 || true`. Both binaries exit
     `2` for `--help` by design (a usage exit), so the steps now run under `set -o pipefail`,
     write the output to a file, fail on any other exit code and check that the usage text was
     printed.
   - In `Unit Tests`, the 75% coverage check still only prints a warning (unchanged).
2. **Duplicated work.**
   - `metadata_store_security_gate.yml` re-runs `ruff check src/ tests/ scripts/`, the same command
     as `ci.yml` `lint`. It also runs `tests/metadata_store/`, which the `ci.yml` unit shards and the
     nightly `postgres-scale` job run too.
   - `mcp-conformance.yml` re-runs `tests/mcp_conformance` and the MCP proxy tests, which the unit
     shards run as well. Its CLI vector replay and Server Card validation are unique to it.
   - `collector-ci.yml` ran govulncheck twice; fixed on 2026-12-03 (item 1).
3. **Fixed on 2026-12-02: unfrozen installs** (see item 7 of the fixed list above).
4. **Fixed by #220: `uv` is pinned** in every `setup-uv` step, to the release the image uses (see
   [Pinned build inputs](#pinned-build-inputs-works-today)).
5. **Fixed on 2026-12-02 for the pull-request workflows** (see item 5 of the fixed list above).
   `nightly-scale-gates.yml`, `scorecard.yml` and `cla.yml` still have no group. The first two
   never run on a pull request, so they have no superseded run to cancel.
6. **Path-filtered workflows cannot simply be made required checks.** These are `airflow-live.yml`,
   `airgap-bundle.yml`, `ansible.yml`, `backup-restore-drill.yml`, `collector-ci.yml`, `compose-services.yml`,
   `dashboard.yml`, `helm-kind.yml`, `iac-validate.yml`, `mcp-conformance.yml`,
   `metadata_store_security_gate.yml` and `release-toolchain.yml`.
   A workflow that is skipped by its path filter never reports, so a required check on it would leave
   unrelated pull requests pending. This bears on any future merge rules.
7. **Fixed by #220: Dependabot now watches the composite actions.** The `github-actions` entry
   lists `/` and `/.github/actions/*`, and the capture action's `setup-uv` pin was moved to the
   v10.4.0 SHA the workflows use. See [Pinned build inputs](#pinned-build-inputs-works-today).
8. **Fixed on 2026-12-03 for SAST: CodeQL default setup is on** (see the section above), including
   the `actions` language, which analyzes the workflows. Nothing else lints the workflows.
9. **Fixed: the repository requires SHA-pinned actions.** The setting is
    `sha_pinning_required: true` (GitHub API, `actions/permissions`, read 2026-12-08), with
    `allowed_actions: all`.
10. **Addressed for scheduled runs: a failed scheduled run now opens an issue.** Before
    `scheduled-run-alerts.yml`, a red scheduled run (the nightly gates, the weekly audits) produced
    no issue and no notification other than GitHub's own email to the person who last edited the
    schedule. The nightly `postgres-scale` job was red on 11 consecutive nights (2026-11-12 to
    2026-11-22). The cause was `pg_restore` 17 on the `ubuntu-latest` image sending
    `SET transaction_timeout` to a Postgres 16 server. It was fixed by pinning the runner (#207).
    The watcher covers every scheduled workflow except Scorecard (informational; see its finding
    above). Opening an issue has been exercised once (#509, 2026-12-05); the automatic close on the next
    successful scheduled run has not been observed, because #509 was closed by hand. A red push or
    pull-request run still notifies only through GitHub's defaults.

### Release and publish workflows

Release and publish workflows were audited separately; findings are tracked privately.

## Where releases are built and published

Releases are built and published only by this repository's workflows, and mirrors do not run release
workflows (works today). `release.yml`,
`publish-pypi.yml`, `release-image.yml` and `publish-chart.yml` start on a `v*` tag, first wait for a
green `ci.yml` run on that commit, and run their jobs only when `github.repository` is
`MSKazemi/novafabric`. The PyPI upload uses trusted publishing: the `pypi` environment mints a
short-lived OIDC token, and no PyPI token is stored. Images and the chart go to GHCR with the
workflow's own token; the optional Docker Hub copy uses a secret of this repository and is skipped
when it is not set. A mirror that carries the same workflow files skips every job, which
`tests/docs/test_publishing_jobs_are_repo_guarded.py` enforces for every job that publishes.

### How a private mirror stays in step

The maintainer also keeps a private mirror that holds the same source, CI files and packaging,
plus unpublished material. The two are kept in step by hand, from the maintainer's checkout:

- A change to the shared files is applied to both repositories; one merged here through a pull
  request is brought into the mirror afterwards. Release tags carry the same name in both and
  point at different commit hashes, because the histories differ, so a mirror hash says nothing
  about a release.
- No workflow copies code, tags or release artifacts from one repository to the other, so the
  synchronization needs no cross-repository token.
- The shared workflow files are guarded by `github.repository`: if the mirror runs one of them,
  every job is skipped, and nothing is built or published there. A release is built from, and
  checked against, the commit in this repository only.

## Guards that keep this true

| Guard | What it fails on |
|---|---|
| `tests/docs/test_workflows_run_only_on_the_public_repo.py` | A job without the public-repository `if:` guard |
| `tests/docs/test_workflow_runner_images_are_pinned.py` | A `-latest` runner label; a Postgres service whose major differs from the runner's client tools |
| `tests/docs/test_publishing_jobs_are_repo_guarded.py` | A publishing job that could run outside the public repository |
| `tests/docs/test_release_workflow_is_idempotent.py` | `release.yml` failing when the release already exists |
| `tests/docs/test_release_toolchain_matches_publish.py` | The rehearsal drifting from the publish workflows |
| `tests/test_require_green_ci.py` | The CI-only check passing anything other than a successful `ci.yml` run |
| `tests/test_release_gate.py` | The release gate passing on a missing, stale, late, unreadable or another commit's check |
| `tests/docs/test_ci_workflow_hardening.py` | Any workflow breaking the [workflow security baseline](#workflow-security-baseline-works-today): a missing or unbounded timeout, an unpinned action, broad workflow permissions, a concurrency group that lets one commit's run cancel another's, a checkout under `pull_request_target`, a Python or Node version that differs from the project's, a cache not keyed on a lockfile, a checkout that keeps the token, untrusted data pasted into a `run:` script, a workflow missing from the matrix |
| `tests/docs/test_build_inputs_are_pinned.py` | A tag-pinned action in any workflow or composite action, a Dockerfile image without tag and digest, an unverified or piped-to-shell download, an empty checksum `ARG`, an unversioned `uvx` or `go install`, an `npm install`, a composite action outside Dependabot's reach, a `setup-uv` step without an exact `version:` or with one that differs from the image's uv, a tag-only `services:`/`container:`/`docker run` image, an unbounded `[build-system] requires` (#220) |
| `tests/test_check_api_contract.py` | The `lint` job no longer running `scripts/check_api_contract.py` or no longer checking out full history (the guard needs the release tags); the guard itself letting a removal pass without a MAJOR bump or an addition without a bump (#263) |
| `tests/bench/test_slo_expiry_notice.py` | The `lint` job no longer running `scripts/slo_expiry_notice.py`, which warns (annotation and job summary) from 30 days before a measured entry of `tests/bench/slo_catalog.toml` ends; the notice failing a run by itself. The failure after the end date stays in `tests/bench/test_slo_catalog.py` |
| `tests/docs/test_ci_ok_and_scheduled_alerts.py` | `ci-ok` not needing every other `ci.yml` job, missing `if: always()`, or passing a `failure`/`cancelled` result; `scheduled-run-alerts.yml` watching a list that differs from the scheduled workflows minus Scorecard, acting on non-scheduled runs, writing beyond `issues` or from more than its job, or pasting an expression into its script; both scripts are run against stubbed inputs |
| `tests/docs/test_ci_emergency_override_documented.py` | This page losing the "Emergency override of the main ruleset" or "Where releases are built and published" section, or no longer naming `bypass_actors`, `ci-ok` and the sentence about publishing credentials; the mirror synchronization text going missing, or a workflow or action that pushes git refs |
| `tests/docs/test_dependency_audit_triggers.py` | a `paths:`, branch or type filter on an audit's pull-request trigger; a schedule that is not daily; an audit job or step condition that could skip an audit; a dependency file the audits read that the path rule misses; a pull request whose changed files cannot be listed not failing; `npm-audit-ok` passing a matrix that did not succeed |
| `tests/docs/test_merge_gate_contract.py` | `ci-ok` renamed, matrixed or reported by a second job; `ci.yml` not starting on every pull request; a `ci.yml` job that can be skipped or can hide a failure; a gate workflow that needs a secret or write token on a dependency update, or runs outside the public repository; an audit job name the release manifest no longer finds; the unit suite no longer running the license or link gate; a missing check-state row or an incomplete path-filter list on this page |
