# Release verdict — design proposal for issue #219

> **Status: planned as the release gate; a report-only dry run works today.** Nothing
> described here gates a release. The pure decision function and its offline tests are in
> the repository (`scripts/require_green_ci.py`, `tests/test_release_verdict.py`). No
> publishing workflow calls them. The production gate is still the one in
> [release-process.md](release-process.md): wait for the `ci.yml` run on the tagged commit.
> Changing that is an owner decision (see [Decisions](#owner-decisions-and-prerequisites)).
> See [Dry run](#dry-run-works-today) for the report-only workflow.

## Why

A release is published by four tag-triggered workflows (GitHub Release, PyPI, container
image, Helm chart). Each sits behind one reusable job, `require-green-ci.yml`, which asks a
single question: *did `ci.yml` succeed on this exact commit?* That closes the v0.106.0 hole
(a release published over a red CI), but it answers only that question.

### The real incident: v0.109.0

All of the following are GitHub Actions run records on commit
`9b7b31b9d54af55308f9c6b5b3b07304d8a9e5ed` (2026-11-22).

| Run | Workflow | Trigger / ref | Conclusion |
|---|---|---|---|
| [45044063266](https://github.com/MSKazemi/novafabric/actions/runs/45044063266) | CI | push / `main` | success |
| [45046197086](https://github.com/MSKazemi/novafabric/actions/runs/45046197086) | Collector CI | push / `v0.109.0` | **failure** — job `Vulnerability Scan` (`govulncheck`) |
| [45046197063](https://github.com/MSKazemi/novafabric/actions/runs/45046197063) | Release | push / `v0.109.0` | success |
| [45046196973](https://github.com/MSKazemi/novafabric/actions/runs/45046196973) | Publish to PyPI | push / `v0.109.0` | success |
| [45046197296](https://github.com/MSKazemi/novafabric/actions/runs/45046197296) | Publish container image | push / `v0.109.0` | success |
| [45046197111](https://github.com/MSKazemi/novafabric/actions/runs/45046197111) | Publish Helm chart | push / `v0.109.0` | success |

`govulncheck` reported `GO-2026-6859` (`net/http` in Go 1.26.10, fixed in 1.26.11). The
collector's Go version has since been raised, so this is a **historical** failure, not a
current vulnerability. The point is the process: a security workflow was red on the release
commit and nothing could notice, because nothing asked.

A second gap shows in the same record set: `npm-audit` has path filters and no tag trigger,
so it produced **no run at all** on that commit. A policy that requires evidence on the
release SHA must be told how to get it (see prerequisites).

Which workflows can produce evidence on a release SHA at all depends on their triggers.
`collector-ci` and `metadata_store_security_gate` are path-filtered on `main`, yet both ran on
the v0.109.0 tag push, because GitHub does not apply `paths` filters to tag pushes.
`release-toolchain`, `npm-audit` and `pip-audit` are restricted to `main` (and, for the
audits, schedule and manual dispatch), so they give no tag-push run. That is why the evidence
rules below accept a manual dispatch **on the release tag**.

## What exists today versus what is proposed

| Question | Today (`require_green_ci.py` `verdict`) | Proposed (`decide_release`) |
|---|---|---|
| Which checks count | `ci.yml` only | A reviewed manifest: mandatory, informational, not-yet-implemented |
| Collector CI / audits / license / metadata gate | Not consulted | Mandatory, same SHA |
| Failed job inside a "successful" workflow | Not looked at | Every job of the deciding run must be `success`; a required job that is missing or `skipped` fails |
| Evidence for a different SHA | Filtered by the query only | Any run bound to another SHA → `INVALID` |
| Fork or unexpected workflow file | Not checked | `INVALID` |
| Stale evidence | Not checked (CI) | Audit evidence older than its manifest bound is not evidence |
| Tag commit on `main` | Not checked | Required (compare status), else `INVALID` |
| Tag ↔ approved SHA ↔ package version | Not checked | All three must agree |
| Dispatch from any branch | Gate runs on that ref's HEAD | `INVALID`: only an immutable `vX.Y.Z` tag ref can be a release |
| Who supplies the policy | The candidate's own checkout | The evaluated manifest must equal a trusted digest the candidate cannot set |
| Owner authorization | Implicit in pushing a tag | Explicit record bound to tag, SHA and policy digest, else `BLOCK` |
| Duplicate / partial promotion | Not modelled | `BLOCK`, with a reconciliation instruction |
| Unimplemented check | n/a | Never passes (`BLOCK`) |

## The verdict

One pure function, one result. States, from most to least severe:

| State | Meaning | Authorizes |
|---|---|---|
| `INVALID` | The request is not a release of this repository: wrong repo, wrong ref shape, tag/SHA/version/ancestry mismatch, policy not the trusted one, or evidence bound to another SHA / fork / workflow | no |
| `BLOCK` | A prerequisite of promotion is unmet: no matching owner authorization, a candidate-artifact gate failed or is missing, a check is not implemented, or a promotion is already running, published or partial | no |
| `FAIL` | A mandatory source check failed, or evidence could not be fetched or validated | no |
| `PENDING` | Mandatory evidence is still running or absent **within the allowed wait**. After the timeout it becomes the check's failure state (`FAIL` for source checks, `BLOCK` for candidate-artifact gates) | no |
| `PASS` | Every applicable mandatory check passed on the approved SHA, identity and authorization hold, nothing is in flight | **yes** |

The worst state wins (`INVALID` > `BLOCK` > `FAIL` > `PENDING`). Only `PASS` may authorize
a release. The function does no I/O: callers fetch run and job payloads, `parse_runs` and
`parse_jobs` reject malformed, truncated (pagination) or identity-less data, and
`decide_release` decides from those facts, a clock value and the time already waited.

### Evidence rules (per mandatory check)

1. Every run must be bound to the approved SHA, the canonical repository and the expected
   workflow file; otherwise `INVALID`.
2. Only runs with an allowed event count: a push on `main` or on the release tag, a
   scheduled run where the manifest allows it (and then only within its age bound), or a
   manual dispatch **on the release tag**. A dispatch from any other branch is ignored.
3. The newest eligible run decides (by `created_at`, ties broken by run id). A later failure
   beats an earlier success; a later successful re-run of the same SHA after a failure is
   eligible. Limitation inherited from the existing gate: a re-run keeps its run's original
   `created_at`, so if an **older** run is re-run and fails while a **newer** run succeeded,
   the newer success still decides. That is a narrow fail-open.
4. The run must be complete and `success`, and its jobs must have been retrieved: every
   required job present and `success`, and, for a workflow check, no other job in the run
   failed or skipped. The last part is deliberate and safe, but it means a job that is
   conditionally skipped, or one added later without updating the manifest, makes the check
   fail and the release stop until the manifest is updated.
5. Waivers are not an input. A waiver (for example an audit exception with an expiry date)
   lives inside the check; the verdict sees only whether the check passed. An expired waiver
   therefore fails the check and the release.
6. Runs of an event the check does not accept (for example a fork's `pull_request` run whose
   head is the release commit) are ignored entirely: they are neither evidence nor a reason to
   distrust the evidence, so nobody can invalidate a release by opening a pull request. A run
   of an accepted event that is bound to another SHA, a fork, an unknown repository or the
   wrong workflow file is `INVALID`.
7. An informational check never blocks and never substitutes for a mandatory one.

## Release identity

The caller supplies these facts from trusted sources (not from the candidate's files):

| Fact | Required value |
|---|---|
| repository | the canonical `MSKazemi/novafabric` |
| event | `push` of a tag, or `workflow_dispatch` **on** that tag |
| ref | `refs/tags/vX.Y.Z` (immutable release tag) |
| approved SHA | full 40-hex lowercase; equals the **peeled commit** the tag points at (`git rev-parse <tag>^{commit}`). `v0.109.0` is an annotated tag: its own object id is `01f2d02e…`, not the commit `9b7b31b9…`, and passing the former is `INVALID` |
| ancestry | `compare(base=<sha>, head=main)` is `ahead` or `identical` |
| package version | equals the tag without the leading `v` |
| policy | its digest equals a trusted digest held outside the candidate |
| authorization | names the same tag, SHA and policy digest, with a non-empty approver (see the note below) |
| promotion state | `none` (not in progress, published or partial) |

The verdict checks that an authorization record **names** an approver; it does not
authenticate that person or verify where the record came from. Who may authorize, how the
approver is authenticated and where the record is stored are owner decisions (see below).

Release tags stay immutable (a ruleset already forbids moving or deleting `v*` tags). Trusted
publishing to PyPI, keyless signing, provenance and the minimal permissions of the publish
jobs are not touched by this design.

## Mandatory-check manifest (version 1)

`RELEASE_POLICY_V1` in `scripts/require_green_ci.py`. A check's `on_failure` is the
verdict a failed or absent check produces.

| Key | Workflow | Required jobs | Events accepted | Max age | On failure | Status |
|---|---|---|---|---|---|---|
| `ci` | `ci.yml` | lint, unit (1–6/6), coverage, typecheck, golden-capsule, seal-latency-gate, capture-overhead-gate, web, browser-gates, integration, ci-ok | push, dispatch | — | FAIL | implemented |
| `collector-ci` | `collector-ci.yml` | Lint, Vulnerability Scan, Unit Tests, Spec Corpus Validation, Build Artifacts, Security Scan | push | — | FAIL | implemented |
| `pip-audit` | `pip-audit.yml` | pip-audit (locked deps) | push, schedule, dispatch | 24 h | FAIL | implemented |
| `npm-audit` | `npm-audit.yml` | three package trees | push, schedule, dispatch | 24 h | FAIL | implemented, **needs evidence on the release SHA** |
| `license-policy` | `license-policy.yml` | license policy | push, schedule, dispatch | — | FAIL | implemented |
| `metadata-store-security-gate` | `metadata_store_security_gate.yml` | MetadataStore Security Gate | push, dispatch | — | FAIL | implemented |
| `golden-capsule` | `ci.yml` (job) | golden-capsule | push, dispatch | — | BLOCK | **not implemented** — #225 |
| `oci-candidate-scan` | candidate scan | candidate-scan | push, dispatch | — | BLOCK | **not implemented** — #218 |
| `helm-candidate-smoke` | Helm smoke | helm-smoke | push, dispatch | — | BLOCK | **not implemented** — #224 |
| `build-integrity` | build integrity | build-integrity | push, dispatch | — | BLOCK | **not implemented** — #220 |
| `scorecard`, `release-toolchain`, `docs`, `sdk-ts`, `capture-action` | as named | — | — | — | — | informational |

The workflow and job names of the four not-yet-implemented checks are placeholders: their
owning issues set the real names. While any mandatory check is unimplemented the manifest
cannot return `PASS` — by design. `tests/test_release_verdict.py` also pins every
implemented check's required job names to the real workflow files, so a renamed job fails a
test instead of failing a release.

The 24-hour bound for the two dependency audits and which informational workflows should
become mandatory are open decisions.

**Open design question for #218.** The manifest models the OCI scan as a standalone,
completed run (`candidate-scan`) on the release SHA that exists *before* promotion. A scan
that runs *inside* the publishing job, which is how #218 may well be built, can never be
prior-run evidence for a verdict that has to be computed before that job starts. Either #218
emits a standalone candidate-scan run ahead of promotion, or the verdict must accept "scan
inside the publishing job" as a separate class of check with its own rules. This change does
not decide between them.

**What is and is not satisfiable today.** `npm-audit` has no tag-push trigger and ran on no
commit at the v0.109.0 release. `pip-audit`'s evidence on a release SHA is its push-to-`main`
run, and the 24-hour bound makes that stale for any release tagged more than a day after the
merge. So, as written, the policy cannot be satisfied by a normal release without either a
manual dispatch of each audit **on the release tag** (a real dispatch record shows
`head_branch` equal to the tag name: run 31044026510, a `publish-image` dispatch on `v0.100.0`)
or an age bound measured from the release-candidate time instead of the decision time. The
failure message says which one is missing.

## Flow

```mermaid
flowchart TD
    A[Approved candidate: tag vX.Y.Z on a commit of main] --> B{Identity: repo, tag ref shape,<br/>tag = approved SHA, on main,<br/>version = tag, trusted policy}
    B -- no --> INV[INVALID: stop]
    B -- yes --> C{Exact-SHA evidence for every<br/>mandatory source check<br/>run bound to SHA, fresh, all jobs success}
    C -- failed or unusable --> F[FAIL]
    C -- running or absent --> P[PENDING, then FAIL or BLOCK at the timeout]
    C -- all passed --> D{Candidate artifacts built once<br/>and gated: image scan, chart smoke,<br/>golden capsule, build integrity}
    D -- missing, failed or not implemented --> BL[BLOCK]
    D -- passed --> E{Explicit owner authorization<br/>for this tag, SHA and policy digest}
    E -- no --> BL
    E -- yes --> G{Promotion state is none}
    G -- in progress, published, partial --> BL
    G -- none --> PASS[PASS: the only state that may publish]
    PASS --> H[Publish the already-verified artifacts]
    H --> I[Post-publish verification]
    I -- mismatch or one channel missing --> R[Visible reconciliation state:<br/>incident, no invented rollback]
```

The candidate-construction and post-publish boxes belong to other issues (#218, #220,
#221, #224, #225); #219 only defines the verdict they feed.

## Threat model

| Threat | Control in the verdict | Residual |
|---|---|---|
| A tag on a red or unrelated commit | exact SHA, ancestry on `main`, all mandatory checks | rulesets that stop red commits reaching `main` are #216 |
| Green run of another commit presented as evidence | any run bound to another SHA → `INVALID` | none for the pure function; fetching must use the SHA filter |
| A newer failing attempt hidden behind an older pass | newest eligible run decides | none |
| A security workflow that failed but is not consulted (the v0.109.0 case) | manifest of mandatory checks | the manifest itself is the control: changes need review and a new digest |
| Skipped or missing job inside a green workflow | required jobs must exist and pass; no failed/skipped sibling | a job renamed upstream fails a drift test |
| Stale dependency audit | per-check age bound | the bound is a policy choice |
| Candidate edits the policy to drop a check | evaluated policy must equal a trusted digest | **Advisory against accidents only today.** `require-green-ci.yml` sparse-checks `scripts/require_green_ci.py` out of the **tag itself**, and the publishing jobs `needs:` that gate from the same tag. A candidate that edits the evaluator, or drops `needs: ci-green`, bypasses every check here, the digest comparison included. It becomes a real control only when the evaluator runs from a trusted ref the candidate cannot change (a required workflow, environment or ruleset: #216) |
| Manual dispatch from an attacker-controlled branch | only an immutable release tag ref is a release | PyPI-side trusted-publisher conditions are outside this repository |
| API timeout, truncated or malformed response | parsing rejects it; unusable evidence fails | none |
| Waiver abuse | no waiver input; expiry lives in the audit scripts | the audit scripts' own review |
| Two promotions at once, or a retry after a partial publish | promotion state must be `none` | recording that state atomically is a prerequisite |
| A check that was never built counted as passing | unimplemented checks never pass | none |

## Failure, retry and partial release

* **Retry before publication.** A failed or cancelled check is re-run for the **same SHA**;
  the newest attempt decides. Re-tagging is never the retry mechanism (tags are immutable).
* **Re-running is for transient failures only.** `govulncheck` reads a database that changes
  over time and tags are immutable, so a tag whose gate fails permanently (a new advisory, a
  waiver that expired) cannot be fixed by re-running the same SHA. It needs a new version
  and leaves the failed tag behind as an orphan. Re-running the same SHA only helps with
  flakes and infrastructure failures.
* **Timeout.** Missing evidence after the wait is a failure, never a pass.
* **Partial publication.** If one channel published and another did not, the promotion
  state is `partial` and every later verdict is `BLOCK` with a reconciliation instruction.
  There is no automatic atomic rollback: registries do not offer one. A human decides to
  yank, deprecate, or complete the remaining channels. Making that state visible and
  recorded is the work of #221.

## Offline tests

`tests/test_release_verdict.py` runs against fake GitHub payloads built from the real
v0.109.0 run records. No network, no publish. It covers: all-green `PASS`; the historical
case (the current CI-only decision accepts it, the proposed decision rejects it and names
the failed job); pip-audit and npm-audit failures; missing evidence turning `PENDING` into
`FAIL`; evidence from another SHA; newest-attempt rules both ways; skipped and missing
jobs; arbitrary-branch dispatch; tag not on `main`; wrong repository and fork evidence;
missing or mismatched authorization; failed or missing image, chart and golden-capsule
gates; API errors, malformed or truncated payloads and missing job identity; duplicate,
published and partial promotions; staleness; informational checks; severity order; fork
`pull_request` runs at the same SHA being ignored while an accepted-event fork run is
`INVALID`; null `head_repository` and `head_branch` values; the run-id tie-break; digest
sensitivity to every manifest field; the peeled-commit rule; the exact failure instructions;
and that no publishing workflow references the new functions (only the report-only dry run
does).

## Dry run (works today)

`release-verdict-dry-run.yml` evaluates this verdict for one release tag and only reports it.
It runs only when dispatched from `main` (a dispatch from another ref is skipped), so the
evaluator is `main`'s copy rather than the candidate's:

```bash
gh workflow run release-verdict-dry-run.yml --ref main -f tag=v0.110.0
```

It reads the facts from the GitHub API, never from the candidate's files:

- the commit the tag points at (an annotated tag is peeled);
- whether `main` contains it;
- the package version in that commit's `pyproject.toml`;
- the runs and jobs of every implemented check in the manifest on that commit.

It prints one line per check and the verdict, to the log and the job summary. A check whose run
is still going, or that has no usable run yet, is reported `PENDING`: a gate would wait for it, and
fail it only at its timeout. Two simplifications
apply until the owner decides decisions 2 and 13 below. No authorization record exists, so a dry
run always lacks one and reports `BLOCK`. Promotion is assumed `none`. The run exits 0 whatever
the verdict, and no publishing workflow waits on it. The same report runs locally with
`GITHUB_TOKEN=... python3 scripts/require_green_ci.py --repo MSKazemi/novafabric --verdict-dry-run vX.Y.Z`.

For v0.110.0, run on 2026-12-06, the dry run reported:

| Check | Result |
|---|---|
| `ci`, `collector-ci`, `license-policy`, `metadata-store-security-gate` | pass on the tag's commit |
| `pip-audit` | pending: its only run on that commit was more than 24 hours old, so a release would fail it at the timeout (decision 3) |
| `npm-audit` | pending: no run on that commit, so a release would fail it at the timeout (decision 3) |
| `golden-capsule`, `oci-candidate-scan`, `helm-candidate-smoke`, `build-integrity` | block: still marked not implemented in the manifest |
| Authorization | block: none recorded |

The verdict was `BLOCK`. All five informational checks passed.

## Golden-capsule receipt check (experimental, offline)

`check_golden_receipt` in `scripts/require_green_ci.py` answers one question about the
`golden-capsule` artifact that `ci.yml` uploads: is it evidence about **this** release
commit? It takes the release facts, the `ci.yml` runs and jobs on the commit, the run's
artifact listing, the downloaded zip and a clock value. It does no I/O.

**It is not part of the verdict.** Nothing calls it: no workflow, no dry run. `golden-capsule`
stays *not implemented* in `RELEASE_POLICY_V1`, and the policy digest is unchanged.

| It requires | Otherwise |
|---|---|
| The release identity holds and the request declares `RELEASE_POLICY_V1`'s digest | `INVALID` |
| The deciding `ci.yml` run and its `golden-capsule` job succeeded, by the manifest's own evidence rules | `PENDING` while absent or running, `BLOCK` if unsuccessful, `INVALID` for another SHA, fork or workflow |
| One `golden-capsule` job in the run, recorded as `completed`, and exactly one `golden-capsule` artifact uploaded between that job's start and end | `BLOCK` (missing, stale or ambiguous) |
| That artifact names the run, the release SHA and the canonical repository | `INVALID` |
| Not expired | `BLOCK` (stale) |
| The zip's sha256 equals the digest GitHub recorded | `BLOCK` with no digest or no download, `INVALID` if different |
| Exactly the expected files, stored or deflated, bounded in size, each a JSON object | `BLOCK` |
| Both profile reports name the release SHA and package version | `INVALID` |
| Both reports record an unmodified example directory and a successful walkthrough, and the signed profile proved its seals | `BLOCK` |
| Verifier results: signed capsules valid, zero-key capsules unsealed, every broken copy refused | `BLOCK` |

The upload window is taken from the job, not from the run's `run_started_at`, because of two
GitHub behaviours (seen on `pull_request` runs, which this check never accepts as evidence):

* "Re-run failed jobs" restarts the run but keeps a job that already passed, with its
  first-attempt times and artifact (runs 47648088418, 47627137069, 47195519351).
* A job that *is* re-run leaves its earlier artifact listed under the same name (run
  47648088418 lists `unit-shard-5` twice).

Checked by hand on 2026-12-08 against the real records and artifact of
[run 48144611124](https://github.com/MSKazemi/novafabric/actions/runs/48144611124) (a push to
`main`, with a hypothetical `v0.110.0` request for that commit, which carries that version but
is not the tagged release): `PASS` on the real inputs, `BLOCK` or `INVALID` when each was
broken. Tests: `tests/test_release_golden_receipt.py`.

What a `PASS` does **not** show:

* **Not the published wheel.** The job builds its own wheel; `publish-pypi.yml` builds another.
  The receipt records the source commit and version, not the wheel's digest.
* **Not a clean source tree.** The report's `lab_has_uncommitted_changes` covers
  `examples/evidence_lab` only. A modified `src/` would not show; CI's fresh checkout is what
  rules it out.
* **Not re-judged.** From each verifier result only `sealed` and `valid` are read. The diff,
  replay and lineage outcomes count through the walkthrough's own report.
* **Not signed.** The files are written by the candidate commit's own `ci.yml` and example
  code, so a candidate that changes them can write a passing receipt. This is the same residual
  as in the [threat model](#threat-model) (#216).
* **Not all of #225.** The default prompt and response privacy criterion is still open. The
  replay-fidelity and MCP tests in the same job count only through the job's conclusion.
* **Seven days.** The artifact's retention is 7 days. A release tagged later needs a new CI run
  on the tag (`gh workflow run ci.yml --ref vX.Y.Z`).

### Next owner decision: what must golden evidence be about?

| Option | Meaning | Cost and residual |
|---|---|---|
| **A. The source commit** (what this check proves) | Make `golden-capsule` implemented with this check; the gate downloads the artifact (`actions: read`) | Smallest. Changes the policy digest. The published wheel itself is not exercised |
| **B. The published wheel** | Build once: the golden job runs against the wheel `publish-pypi.yml` then publishes | Strongest. Changes a publishing workflow |
| **C. Matching rebuilds** | Record the wheel's sha256 in the receipt and compare it with the published build | Needs a rebuild-reproducibility proof that does not exist yet (#220) |

Recommendation: **A** as the check, then **B** as its own slice. Separately decide whether A may
be activated while #225's privacy criterion is open.

## Owner decisions and prerequisites

| # | Decision or prerequisite | Related issue |
|---|---|---|
| 1 | Make the verdict the release gate (replacing the CI-only question), after the prerequisites below | #219 |
| 2 | Where the trusted policy digest and the promotion state are stored, outside the candidate | #219 |
| 3 | `npm-audit` (no tag trigger, no run on the v0.109.0 commit) and `pip-audit` (evidence is a push-to-`main` run that goes stale after 24 h) must produce evidence on the release SHA: a dispatch on the release tag, or an age bound measured from the release-candidate time. Without one of these the policy is unsatisfiable for a normal release | #217, #219 |
| 4 | Which informational workflows become mandatory; the audit age bound | #219 |
| 5 | Built-wheel and golden-capsule evidence | #225 |
| 6 | Candidate image scan before any production tag exists | #218 |
| 7 | Helm install and smoke evidence | #224 |
| 8 | Pinned build inputs and build integrity | #220 |
| 9 | Release manifest and post-publish verification; partial-publication visibility | #221 |
| 10 | Required checks and review rules on `main`; restricting who can publish | #216 |
| 11 | Restricting or removing manual dispatch of publishing workflows | #219 |
| 12 | Where the evaluator runs from, so a candidate cannot edit it or drop its `needs:` (required workflow, environment or ruleset) | #216, #219 |
| 13 | Who may authorize a release, how the approver is authenticated and where the authorization record is stored | #219 |
| 14 | How a standalone-versus-in-job image scan is represented in the verdict | #218, #219 |
| 15 | Housekeeping outside this change: link this page from the docs index, a ROADMAP and CHANGELOG entry, and whether the threat-model prose belongs in a private ADR rather than a public page | #219 |
| 16 | What golden-capsule evidence must be about: the source commit, the published wheel, or matching rebuilds (see [Next owner decision](#next-owner-decision-what-must-golden-evidence-be-about)) | #219, #225 |

## What this does not do

It changes no publishing workflow, ruleset, environment or registry setting. The dry run
publishes, tags and dispatches nothing, and no release waits on it. The existing gate and its
tests are unchanged.
