# RFC-0002 — Required checks, review rules and emergency override on `main`

**Status:** Draft
**Authors:** @MSKazemi
**Reviewers:** @MSKazemi (maintainer); sponsor: none yet (see Unresolved questions)
**Comment window:** not started
**Related:** issue [#216](https://github.com/MSKazemi/novafabric/issues/216), issue [#219](https://github.com/MSKazemi/novafabric/issues/219) (release verdict, not changed here)

## Summary

Keep `ci-ok` as the required check, and add the two dependency vulnerability audits that do not
block a merge today: `pip-audit`, by its existing job, and `npm audit`, through one stable
aggregate job. Add no license check, because `ci-ok` already carries that gate. Require no
approving review until a second person can give one. Record every emergency override in an issue.
Nothing here is implemented; accepting this RFC would not by itself change a repository setting.

## Motivation

Observed on 2026-12-08, from the GitHub API and the tree at `4451d21d`:

- `main` requires exactly one check, `ci-ok`, with no bypass actors. Two other rulesets block
  force-push and deletion of `main`, and any change to `v*` tags.
- `pip-audit.yml` and `npm-audit.yml` report on pull requests but are not required. A pull request
  with a HIGH or CRITICAL advisory can be merged.
- The Python license policy is **not** a gap. `tests/packaging_metadata/test_license_policy.py`
  runs the same evaluation over the same locked install as `license-policy.yml`, inside the unit
  shards that `ci-ok` needs. Removing one declaration fails both.
- No ruleset requires a pull request or a review. None of the 40 most recently merged pull requests
  had an approving review. [MAINTAINERS](../../MAINTAINERS.md) lists one maintainer and no steward.
- The emergency procedure is "disable the ruleset, enable it again"
  ([CI workflows](../ci.md)); nothing says what to record.

## Detailed design

### D1. Required checks

| Required context | Source | Change needed |
|---|---|---|
| `ci-ok` | `ci.yml` | none |
| `pip-audit (locked deps)` | `pip-audit.yml` | none: it already reports on every pull request |
| `npm-audit-ok` | `npm-audit.yml` | new aggregate job; remove the `paths:` filter from the `pull_request` trigger only |

`npm-audit-ok` needs the matrix job, runs with `always()`, and fails unless the matrix concluded
`success`. It gives the ruleset one name that survives adding or removing a package tree. The
`push` filter, the schedule, the waiver files and the gate scripts stay as they are, and no audit
runs twice. A pull request that changes no lockfile gains four jobs of 8 to 22 seconds each
(measured on two runs).

License policy and link check stay inside `ci-ok`. Neither `license policy (ADR-0024)` nor
`documentation links resolve` becomes a second required context.

### D2. Behaviour of a required check

| State | Rule |
|---|---|
| Applicable | The check reports on every pull request to `main` and must conclude `success` |
| Not applicable | Decided inside the job, which concludes `success` and prints why. Never by a path filter (the check would stay pending) or a job-level `if:` (the job would be skipped and count as passed) |
| Failed | `failure`, `cancelled` or timed out: the merge is blocked |
| Missing | Not reported on the commit: the merge is blocked. No one substitutes a manual run, whose checks do not satisfy a ruleset |
| Unexpectedly skipped | A defect. A contract test refuses job conditions that could cause it |

### D3. `ci-ok` rejects `skipped`

Today `ci-ok` accepts `skipped`. No `ci.yml` job can legitimately be skipped on a pull request in
this repository, so rejecting it costs nothing and catches what a static test cannot. The check
name does not change. A future conditional job would need to be named in an explicit allowlist.

### D4. Review

Require no approving review and no code-owner review now. GitHub does not let an author approve
their own pull request, so with one maintainer and no bypass, either rule would block every change
the maintainer authors. Revisit when a second person has write access. Until then, acceptance
criterion 3 of #216 ("approved reviews") stays **not met**, and no document may claim otherwise.

### D5. Emergency override

Only the repository owner may disable a ruleset, and only to land a fix that cannot pass a
required check for a reason outside the change (an outage, or an advisory with no fixed release
and no time to review a waiver). Steps:

1. Open an issue naming the reason, the commit and the expected duration (at most 4 hours).
2. Disable the one ruleset concerned. Never the force-push or tag rulesets.
3. Land the commit, enable the ruleset again.
4. Run `ci.yml` on the landed commit, and record the run and the ruleset history entry
   (`GET /repos/{owner}/{repo}/rulesets/{id}/history`) in the issue before closing it.

A time-boxed waiver in `.pip-audit-waivers.toml` or `.npm-audit-waivers.toml` is preferred to an
override whenever the failure is an advisory.

### D6. Strict up-to-date policy

Keep it off. Turning it on would require each open pull request to be updated and re-tested after
every merge.

## Drawbacks

- A newly published advisory turns **every** pull request red, unrelated ones included, until it is
  fixed or waived.
- Two advisories in different packages can deadlock two single-package security updates, each still
  failing on the other. The way out is one pull request that fixes both, or a waiver.
- An expired waiver blocks every merge from the day it expires.
- An outage of the npm registry or the advisory service blocks merges.
- D4 leaves one person able to merge their own unreviewed change. That is the state today; this RFC
  records it instead of removing it.

## Alternatives considered

- **Call the audit workflows from `ci.yml` so that `ci-ok` covers them.** Keeps one required name,
  but either runs each audit twice or removes the triggers whose runs the release verdict of #219
  reads, and it renames the jobs that verdict looks for.
- **Require the four `npm-audit (<tree>)` contexts.** Needs a settings change whenever a package
  tree is added.
- **Require `license-policy` too.** Duplicate enforcement of a gate `ci-ok` already carries.
- **Require one approval with an admin bypass.** The only person who can merge could skip it, and so
  could any automation holding that person's token.
- **A second account of the maintainer, or a bot, as approver.** It would produce an approval, not a
  review.

## Prior art

The `ci-ok` pattern (one aggregate job as the required check) is already used here.
[GitHub's guidance](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/collaborating-on-repositories-with-code-quality-features/troubleshooting-required-status-checks)
describes the pending and skipped cases that D2 is written around.

## Unresolved questions

1. Who is the eligible second reviewer, and when? D4 depends on it.
2. The RFC process asks for a sponsor, and no steward exists. Does the lead's decision suffice, as
   [GOVERNANCE](../../GOVERNANCE.md) says for voting before a steering committee exists?
3. Should CodeQL results, or Collector CI (govulncheck, Go licenses), block a merge? Both need a
   different mechanism (a code-scanning rule; a path-aware aggregate) and are left out.
4. The `github.repository` guard on every job means a rename or transfer without updating it would
   skip `ci-ok`, which GitHub counts as passed. Is a procedure enough?

## Adoption / migration plan

Each step needs the previous one, and steps 3 and 5 are settings changes that only the owner makes.

1. Implement D1's workflow change and D3, with contract tests, in one pull request.
2. Confirm that all three contexts report on a normal pull request, a dependency-update pull request
   and a documentation-only pull request, and record the run links.
3. Add the two contexts to the "ci-ok required" ruleset.
4. Negative test: open a pull request that pins a release with a known HIGH advisory, record that
   GitHub reports it as blocked, and close it unmerged.
5. Rollback, if anything deadlocks: remove the two contexts from the ruleset. `ci-ok` stays.

Contributors change nothing. Mirroring from this repository to another is unaffected, since the
rules apply to `main` here. The release workflows and the release verdict are unchanged:
`npm-audit-ok` fails only when a matrix job did
not succeed.

## Security and threat-model impact

Narrows one supply-chain gap: a known HIGH or CRITICAL dependency advisory could no longer reach
`main` without a recorded, expiring waiver or a recorded override. It does not defend against a
change that edits a workflow or a gate script in the same pull request (the pull request's own
copy runs), nor against the owner's account being compromised.

## Decision log

| Date | Author | Note |
|---|---|---|
| 2026-12-08 | @MSKazemi | Initial draft, AI-assisted |
