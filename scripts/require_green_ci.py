#!/usr/bin/env python3
# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Block a release until every mandatory check has passed on the exact commit (ADR-0316).

v0.106.0 was published while CI was red on the tagged commit, and v0.109.0 while
``Collector CI`` was. Every tag-triggered publishing workflow therefore ``needs:`` a job
that runs this script on the release tag, and it **fails closed** unless every mandatory
check of ``RELEASE_POLICY_V1`` has evidence that:

* is about ``$GITHUB_SHA``, from this repository and the expected workflow file;
* comes from a run on ``main`` that was started before the tag was pushed;
* is at most 24 hours old when the gate decides;
* completed with every required job ``success``.

A check with no such run fails after a short grace; a run that is still going is waited
for, up to ``--timeout``; an API error or an answer that cannot be read is a failure.
A mandatory check that is not implemented blocks: none is skipped.

``--wheel-smoke`` waits for one more result, which only the tag produces: ``publish-pypi.yml``
runs the wheel it built before uploading it, and the other channels publish nothing unless
that job succeeded for this tag and commit.

``--pre-tag vX.Y.Z --sha <commit>`` asks the same question before the tag exists.
``--ci-only`` (a run that publishes nothing) asks only whether ``ci.yml`` passed.

Stdlib only; talks to the REST API with the job's ``GITHUB_TOKEN`` (needs
``actions: read`` and ``contents: read``).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import io
import json
import os
import re
import sys
import time
import tomllib
import urllib.request
import zipfile
import zlib
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

API = "https://api.github.com"

Fetch = Callable[[str], dict[str, Any]]


@dataclass(frozen=True)
class Verdict:
    """``state`` is ``pass``, ``fail`` or ``wait``."""

    state: str
    message: str
    #: A release pass only: a publishing job must refuse after this.
    publish_before: datetime | None = None


def verdict(runs: list[dict[str, Any]], *, waited: float, grace: float) -> Verdict:
    """Decide from the ``ci.yml`` runs recorded for one commit."""
    if not runs:
        if waited < grace:
            return Verdict("wait", "no CI run for this commit yet")
        return Verdict(
            "fail",
            "no CI run exists for this commit (push CI runs only on the pushed head). "
            "Run it with `gh workflow run ci.yml --ref <tag>`, then re-run this workflow.",
        )
    # The newest attempt is the one that counts: a re-run supersedes a failure.
    latest = max(runs, key=lambda r: (r.get("created_at") or "", r.get("id") or 0))
    url = latest.get("html_url", "")
    if latest.get("status") != "completed":
        return Verdict("wait", f"CI is {latest.get('status')}: {url}")
    if latest.get("conclusion") == "success":
        return Verdict("pass", f"CI passed on this commit: {url}")
    return Verdict(
        "fail",
        f"CI concluded {latest.get('conclusion')!r} on this commit: {url}\n"
        "Fix it (or re-run it if it was cancelled or flaked), then re-run this job.",
    )


def _github_fetch(token: str) -> Fetch:
    def fetch(path: str) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 - fixed https API host
            f"{API}{path}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            return dict(json.load(response))

    return fetch


def wait_for_green(
    fetch: Fetch,
    repo: str,
    sha: str,
    *,
    workflow: str,
    timeout: float,
    grace: float,
    interval: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Verdict:
    start = clock()
    while True:
        data = fetch(f"/repos/{repo}/actions/workflows/{workflow}/runs?head_sha={sha}&per_page=50")
        waited = clock() - start
        result = verdict(list(data.get("workflow_runs", [])), waited=waited, grace=grace)
        if result.state != "wait":
            return result
        if waited >= timeout:
            return Verdict("fail", f"gave up after {timeout:.0f}s — {result.message}")
        print(f"require-green-ci: {result.message}; checking again in {interval:.0f}s", flush=True)
        sleep(interval)


# ---------------------------------------------------------------------------
# Release verdict (issue #219). The release gate below (``wait_for_release``) enforces
# every mandatory check of ``RELEASE_POLICY_V1``. The full decision (``decide_release``)
# also blocks on owner authorization and on promotion state; nothing records those, so
# only the report-only dry run calls it (docs/release-verdict-design.md).
#
# Why the manifest: v0.109.0 was published while ``Collector CI`` (its ``govulncheck``
# job) had failed on the very same commit, because the gate asked about ``ci.yml``
# only. The evaluation itself does no I/O -- callers fetch, ``parse_runs`` /
# ``parse_jobs`` validate -- so every branch is testable offline.
# ---------------------------------------------------------------------------
CANONICAL_REPO = "MSKazemi/novafabric"
DEFAULT_BRANCH = "main"
_TAG_REF = re.compile(r"^refs/tags/(v\d+\.\d+\.\d+)$")
_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
#: GitHub's compare(base=<release sha>, head=main) status when main contains the commit.
_MAIN_CONTAINS = frozenset({"ahead", "identical"})
_PROMOTION_OK = "none"
_SEVERITY = {"PASS": 0, "PENDING": 1, "FAIL": 2, "BLOCK": 3, "INVALID": 4}
_RELEASE_TAG = re.compile(r"v\d+\.\d+\.\d+")
#: Evidence older than this is not evidence for a release.
_DAY = 24 * 3600
#: How long the jobs after a passed gate may take to publish, however old its evidence.
_PIPELINE_ALLOWANCE = timedelta(hours=3)


class EvidenceError(Exception):
    """Evidence could not be fetched or is not what GitHub's API documents: never a pass."""


@dataclass(frozen=True)
class CheckSpec:
    """One entry of the release manifest.

    ``level`` is ``mandatory`` (must pass) or ``informational`` (reported, never blocks and
    never stands in for a mandatory check). ``implemented=False`` marks a check whose
    owning issue has not landed: it can never pass, so the manifest cannot authorize a
    release until it exists. ``on_failure`` is the verdict a failed or absent check
    produces: ``FAIL`` for source checks, ``BLOCK`` for candidate-artifact gates.
    There is deliberately no waiver field: a waiver lives inside the check itself (the
    audit scripts expire theirs) and the verdict only sees the check's conclusion.
    """

    key: str
    workflow_path: str
    level: str = "mandatory"
    required_jobs: tuple[str, ...] = ()
    events: tuple[str, ...] = ("push", "workflow_dispatch")
    all_jobs_must_pass: bool = True
    max_age_s: int | None = _DAY
    on_failure: str = "FAIL"
    implemented: bool = True
    owner_issue: str = ""
    # A push of this workflow counts only from the default branch: its push of a v* tag
    # is the publication itself, not a check of the commit.
    push_on_main_only: bool = False
    # Jobs, by the name GitHub lists, that may conclude ``skipped`` in the deciding run because
    # its workflow skips them by design there. Any other conclusion of theirs still blocks.
    skipped_by_design: tuple[str, ...] = ()


_WF = ".github/workflows/"
_CI_JOBS = (
    "lint",
    *(f"unit ({n}/6)" for n in range(1, 7)),
    "coverage",
    "typecheck",
    "golden-capsule",
    "seal-latency-gate",
    "capture-overhead-gate",
    "web",
    "browser-gates",
    "integration",
    "sdk-ts",
    "ci-ok",
)
_AUDIT_EVENTS = ("push", "schedule", "workflow_dispatch")

#: The release manifest, version 1 (design). Edit it only through review: its digest is
#: what an owner authorization binds to, and what a candidate cannot override.
RELEASE_POLICY_V1: tuple[CheckSpec, ...] = (
    CheckSpec("ci", f"{_WF}ci.yml", required_jobs=_CI_JOBS),
    CheckSpec(
        "collector-ci",
        f"{_WF}collector-ci.yml",
        required_jobs=(
            "Lint",
            "Vulnerability Scan",
            "Unit Tests",
            "Spec Corpus Validation",
            "Build Artifacts",
            "Security Scan",
        ),
    ),
    CheckSpec(
        "pip-audit",
        f"{_WF}pip-audit.yml",
        required_jobs=("pip-audit (locked deps)",),
        events=_AUDIT_EVENTS,
    ),
    CheckSpec(
        "npm-audit",
        f"{_WF}npm-audit.yml",
        required_jobs=(
            "npm-audit (ui/dashboard)",
            "npm-audit (packages/nova-dashboard)",
            "npm-audit (packages/nova-sdk-ts)",
            "npm-audit (.github/tools/mcp-inspector)",
            "npm-audit (examples/typescript-ai-sdk)",
        ),
        events=_AUDIT_EVENTS,
    ),
    CheckSpec(
        "license-policy",
        f"{_WF}license-policy.yml",
        required_jobs=("license policy (ADR-0024)",),
        events=_AUDIT_EVENTS,
    ),
    CheckSpec(
        "metadata-store-security-gate",
        f"{_WF}metadata_store_security_gate.yml",
        required_jobs=("MetadataStore Security Gate",),
    ),
    # The `golden-capsule` job of the same ci.yml run; its artifact is not verified here.
    CheckSpec(
        "golden-capsule",
        f"{_WF}ci.yml",
        required_jobs=("golden-capsule",),
        all_jobs_must_pass=False,
        on_failure="BLOCK",
        owner_issue="#225",
    ),
    # A scan-only run on main: the publishing workflow on the push of a release commit, or
    # a manual run of it from a branch.
    CheckSpec(
        "oci-candidate-scan",
        f"{_WF}release-image.yml",
        required_jobs=("Build candidate, scan, promote by digest",),
        events=("push", "workflow_dispatch"),
        push_on_main_only=True,
        on_failure="BLOCK",
        owner_issue="#218",
        # Evidence is a run on main, which publishes nothing, so require-green-ci.yml skips
        # the smoke of the built wheel. The publishing run on the tag still waits for it.
        skipped_by_design=("ci-green / built wheel",),
    ),
    CheckSpec(
        "helm-candidate-smoke",
        f"{_WF}helm-kind.yml",
        required_jobs=("helm-smoke",),
        events=("push", "schedule", "workflow_dispatch"),
        push_on_main_only=True,
        on_failure="BLOCK",
        owner_issue="#224",
    ),
    # Reported, never blocking, never a substitute for a mandatory check.
    CheckSpec(
        "scorecard",
        f"{_WF}scorecard.yml",
        level="informational",
        events=_AUDIT_EVENTS,
        max_age_s=None,
    ),
    CheckSpec(
        "release-toolchain",
        f"{_WF}release-toolchain.yml",
        level="informational",
        max_age_s=None,
    ),
    CheckSpec("docs", f"{_WF}docs.yml", level="informational", max_age_s=None),
    CheckSpec("capture-action", f"{_WF}capture-action.yml", level="informational", max_age_s=None),
)


def policy_digest(policy: tuple[CheckSpec, ...]) -> str:
    """Stable sha256 of a manifest: what an authorization binds to and a candidate cannot change."""
    canonical = json.dumps([asdict(spec) for spec in policy], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class ReleaseRequest:
    """Facts about the candidate, gathered by a trusted caller (never read from the candidate).

    ``tag_target_sha`` must be the PEELED commit the tag points at (``git rev-parse
    <tag>^{commit}``): an annotated tag, such as v0.109.0, has its own object id that is not
    the commit. ``main_vs_sha`` is GitHub's compare status for ``base=<sha>, head=main`` and
    ``promotion`` the recorded publication state: none | in_progress | published | partial.
    """

    repository: str
    event_name: str
    ref: str
    sha: str
    tag_target_sha: str | None
    main_vs_sha: str | None
    package_version: str | None
    policy_digest: str
    trusted_policy_digest: str
    authorization: dict[str, Any] | None
    promotion: str
    #: When the tag was pushed: a run started later is not evidence. None: not pushed yet.
    tagged_at: datetime | None = None


@dataclass(frozen=True)
class Evidence:
    """Validated runs of one workflow for the candidate and the jobs of each run."""

    runs: tuple[dict[str, Any], ...]
    jobs: dict[int, tuple[dict[str, Any], ...]]


@dataclass(frozen=True)
class ReleaseVerdict:
    """``state`` is PASS, FAIL, PENDING, INVALID or BLOCK; only PASS authorizes a release."""

    state: str
    reasons: tuple[str, ...]
    notes: tuple[str, ...] = ()

    @property
    def authorizes(self) -> bool:
        return self.state == "PASS"


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise EvidenceError(f"timestamp is not a string: {value!r}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EvidenceError(f"unparseable timestamp {value!r}") from exc
    if parsed.tzinfo is None:
        raise EvidenceError(f"timestamp without a timezone: {value!r}")
    return parsed


def _listing(payload: Any, key: str) -> list[Any]:
    if not isinstance(payload, dict) or not isinstance(payload.get(key), list):
        raise EvidenceError(f"payload has no {key!r} list")
    items: list[Any] = payload[key]
    total = payload.get("total_count")
    if type(total) is not int:  # without it a truncated page looks like the whole listing
        raise EvidenceError(f"{key}: total_count is missing or not an integer: {total!r}")
    if total > len(items):
        raise EvidenceError(f"truncated {key}: {len(items)} of {total} returned (pagination)")
    return items


def parse_runs(payload: Any) -> tuple[dict[str, Any], ...]:
    """Validate a ``/actions/workflows/<w>/runs?head_sha=`` payload; anything odd raises."""
    runs = []
    for raw in _listing(payload, "workflow_runs"):
        if not isinstance(raw, dict):
            raise EvidenceError("a workflow run is not an object")
        rid, repo = raw.get("id"), raw.get("head_repository")
        if not isinstance(rid, int) or isinstance(rid, bool):
            raise EvidenceError(f"run id is not an integer: {rid!r}")
        for field in ("status", "head_sha", "event", "path"):
            if not isinstance(raw.get(field), str):
                raise EvidenceError(f"run {rid}: {field} missing or not a string")
        if "conclusion" not in raw or not isinstance(raw["conclusion"], str | None):
            raise EvidenceError(f"run {rid}: conclusion missing or malformed")
        # GitHub sends null for a deleted fork and for a run with no branch. Such a run is
        # parsed, not fatal: whether it matters depends on its event (see _evaluate).
        for field in ("head_branch", "head_repository"):
            if field not in raw:
                raise EvidenceError(f"run {rid}: {field} missing")
        if not isinstance(raw.get("head_branch"), str | None):
            raise EvidenceError(f"run {rid}: head_branch is not a string or null")
        if repo is not None and (
            not isinstance(repo, dict) or not isinstance(repo.get("full_name"), str)
        ):
            raise EvidenceError(f"run {rid}: head_repository.full_name malformed")
        runs.append({**raw, "created": _timestamp(raw.get("created_at"))})
    return tuple(runs)


def parse_jobs(payload: Any) -> tuple[dict[str, Any], ...]:
    """Validate a ``/actions/runs/<id>/jobs`` payload; a job without identity is an error."""
    jobs = []
    for raw in _listing(payload, "jobs"):
        if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not raw["name"]:
            raise EvidenceError("a job has no name")
        if not isinstance(raw.get("status"), str) or "conclusion" not in raw:
            raise EvidenceError(f"job {raw['name']!r}: status or conclusion missing")
        jobs.append(raw)
    return tuple(jobs)


def _identity_problems(req: ReleaseRequest) -> list[str]:
    """Reasons the request is not a release of the canonical repository (all -> INVALID)."""
    problems = []
    if req.repository != CANONICAL_REPO:
        problems.append(f"repository {req.repository!r} is not the canonical {CANONICAL_REPO!r}")
    if req.event_name not in ("push", "workflow_dispatch"):
        problems.append(f"event {req.event_name!r} cannot release")
    match = _TAG_REF.match(req.ref)
    if not match:
        problems.append(
            f"ref {req.ref!r} is not an immutable release tag refs/tags/vX.Y.Z "
            "(a dispatch from a branch or commit is not a release)"
        )
    if not _FULL_SHA.match(req.sha):
        problems.append(f"approved SHA {req.sha!r} is not a full lowercase 40-hex commit id")
    if req.tag_target_sha != req.sha:
        problems.append(
            f"the tag resolves to {req.tag_target_sha!r}, not the approved {req.sha!r} "
            "(compare the peeled commit, not an annotated tag object's own id)"
        )
    if req.main_vs_sha not in _MAIN_CONTAINS:
        problems.append(
            f"the release commit is not on {DEFAULT_BRANCH} ancestry (compare: {req.main_vs_sha!r})"
        )
    if match and req.package_version != match.group(1)[1:]:
        problems.append(
            f"package version {req.package_version!r} does not match tag {match.group(1)}"
        )
    if req.policy_digest != req.trusted_policy_digest:
        problems.append(
            "the evaluated policy is not the trusted policy (a candidate cannot supply its own)"
        )
    return problems


def _authorization_problem(req: ReleaseRequest) -> str | None:
    tag = _TAG_REF.match(req.ref)
    auth = req.authorization
    if not auth:
        return "no explicit owner authorization for this release"
    if not auth.get("approved_by"):
        return "authorization names no approver"
    if (
        tag is None
        or auth.get("tag") != tag.group(1)
        or auth.get("sha") != req.sha
        or auth.get("policy_digest") != req.policy_digest
    ):
        return "authorization does not match this tag, commit and policy version"
    return None


def _eligible(spec: CheckSpec, run: dict[str, Any]) -> bool:
    """Is this run acceptable release evidence for *spec*?

    Only a run on the default branch: a run on the tag itself starts after the tag.
    """
    return run["event"] in spec.events and run["head_branch"] == DEFAULT_BRANCH


def _how_to_satisfy(spec: CheckSpec, sha: str) -> str:
    """Deterministic instruction for a check that has no usable evidence yet."""
    options = []
    if "workflow_dispatch" in spec.events:
        workflow = _workflow_file(spec)
        options.append(
            f"`gh workflow run {workflow} --ref {DEFAULT_BRANCH}` while {sha[:12]} is its head"
        )
    others = [e for e in spec.events if e != "workflow_dispatch"]
    if others:
        options.append(
            f"a {'/'.join(others)} run of {spec.workflow_path} on {DEFAULT_BRANCH} "
            "on exactly this SHA"
        )
    text = "to satisfy it, before the tag is pushed: " + " or ".join(options)
    if spec.max_age_s is not None:
        text += f"; evidence must be at most {spec.max_age_s / 3600:g}h old"
    return text


def _newest(runs: list[dict[str, Any]]) -> dict[str, Any]:
    return max(runs, key=lambda r: (r["created"], r["id"]))


def _deciding_run(
    spec: CheckSpec, runs: list[dict[str, Any]], now: datetime, tagged_at: datetime | None
) -> tuple[dict[str, Any] | None, str]:
    """(the run that decides *spec*, "") or (None, why there is no usable run)."""
    eligible = [r for r in runs if _eligible(spec, r)]
    if not eligible:
        return None, "no eligible run"
    before = [r for r in eligible if tagged_at is None or r["created"] <= tagged_at]
    if not before:
        return None, "only evidence started after the tag"
    fresh = [
        r
        for r in before
        if spec.max_age_s is None or (now - r["created"]).total_seconds() <= spec.max_age_s
    ]
    if not fresh:
        return None, "only stale evidence"
    return _newest(fresh), ""  # the newest attempt decides


def _evaluate(
    spec: CheckSpec, ev: Evidence | EvidenceError | None, req: ReleaseRequest, now: datetime
) -> tuple[str, str]:
    """(state, reason) of one mandatory check; PENDING is turned into a failure by the caller."""
    fail = spec.on_failure
    if not spec.implemented:
        return "BLOCK", (
            f"{spec.key}: mandatory check is not implemented yet ({spec.owner_issue}); "
            "an unimplemented check never passes"
        )
    if isinstance(ev, EvidenceError):
        return fail, f"{spec.key}: evidence unavailable: {ev}"
    # Runs of an event this check never accepts (a fork's pull_request run, say) are neither
    # evidence nor a reason to distrust the evidence: anyone can open a pull request whose head
    # is the release commit. Identity is enforced only on runs that could count.
    runs = [r for r in (ev.runs if ev else ()) if r["event"] in spec.events]
    if spec.push_on_main_only:
        runs = [r for r in runs if r["event"] != "push" or r["head_branch"] == DEFAULT_BRANCH]
    for r in runs:
        if r["head_sha"] != req.sha:
            return "INVALID", (
                f"{spec.key}: run {r['id']} is bound to a different SHA {r['head_sha'][:12]}, "
                f"not the approved {req.sha[:12]}"
            )
        repo = (r["head_repository"] or {}).get("full_name")
        if repo is None:
            return "INVALID", f"{spec.key}: run {r['id']} has an unknown head repository"
        if repo != CANONICAL_REPO:
            return "INVALID", f"{spec.key}: run {r['id']} comes from {repo}"
        if r["path"] != spec.workflow_path:
            return (
                "INVALID",
                f"{spec.key}: run {r['id']} is from {r['path']}, expected {spec.workflow_path}",
            )
    tag = _TAG_REF.match(req.ref)
    tag_name = tag.group(1) if tag else ""
    latest, why = _deciding_run(spec, runs, now, req.tagged_at)
    # A run on the tag can never pass a check, but a failure there is still a failure
    # of the release commit.
    on_tag = [r for r in runs if r["head_branch"] == tag_name]
    if on_tag:
        last = _newest(on_tag)
        if (
            last["status"] == "completed"
            and last["conclusion"] != "success"
            and (latest is None or last["created"] >= latest["created"])
        ):
            ran = (ev.jobs.get(last["id"]) if ev else None) or ()
            names = ", ".join(j["name"] for j in ran if j["conclusion"] != "success")
            detail = f"; failing jobs: {names}" if names else ""
            return fail, (
                f"{spec.key}: run {last['id']} on the tag concluded {last['conclusion']!r}{detail}"
            )
    if latest is None:
        return "PENDING", f"{spec.key}: {why} for {req.sha[:12]}; {_how_to_satisfy(spec, req.sha)}"
    url = latest.get("html_url", f"run {latest['id']}")
    jobs = (ev.jobs.get(latest["id"]) if ev else None) or None
    failed = [j["name"] for j in jobs or () if j["conclusion"] != "success"]
    if latest["status"] != "completed":
        return "PENDING", f"{spec.key}: run {latest['id']} is {latest['status']}"
    if latest["conclusion"] != "success":
        detail = f"; failing jobs: {', '.join(failed)}" if failed else ""
        return (
            fail,
            f"{spec.key}: latest run {latest['id']} concluded "
            f"{latest['conclusion']!r}{detail} ({url})",
        )
    if jobs is None:
        return fail, f"{spec.key}: jobs of run {latest['id']} were not retrieved"
    present = {j["name"] for j in jobs}
    problems = [f"required job {n!r} is missing" for n in spec.required_jobs if n not in present]
    # Every job, not one per name: a second job of the same name must not hide a failed one.
    for j in jobs:
        if j["name"] not in spec.required_jobs and not spec.all_jobs_must_pass:
            continue
        if j["status"] != "completed":  # conclusion=success beside this contradicts itself
            problems.append(f"job {j['name']!r} is {j['status']!r}")
        elif j["conclusion"] != "success" and not (
            j["conclusion"] == "skipped" and j["name"] in spec.skipped_by_design
        ):
            problems.append(f"job {j['name']!r} concluded {j['conclusion']!r}")
    if problems:
        return fail, f"{spec.key}: run {latest['id']}: " + "; ".join(problems)
    return "PASS", f"{spec.key}: run {latest['id']} passed"


def decide_release(
    policy: tuple[CheckSpec, ...],
    req: ReleaseRequest,
    evidence: Mapping[str, Evidence | EvidenceError],
    *,
    now: datetime,
    waited: float,
    timeout: float,
) -> ReleaseVerdict:
    """The single release verdict. Severity: INVALID > BLOCK > FAIL > PENDING > PASS.

    PENDING (evidence still running or absent) becomes the check's failure state once
    ``waited >= timeout``. Only PASS authorizes a release.
    """
    problems = _identity_problems(req)
    if req.policy_digest != policy_digest(policy):
        problems.append("the policy under evaluation is not the one the request declares")
    if problems:
        return ReleaseVerdict("INVALID", tuple(problems))

    outcomes: list[tuple[str, str]] = []
    notes: list[str] = []
    for spec in policy:
        state, reason = _evaluate(spec, evidence.get(spec.key), req, now)
        if spec.level != "mandatory":
            notes.append(f"informational {reason} [{state}]")
            continue
        if state == "PENDING" and waited >= timeout:
            state, reason = spec.on_failure, f"{reason} (timed out waiting)"
        outcomes.append((state, reason))
    auth = _authorization_problem(req)
    if auth:
        outcomes.append(("BLOCK", auth))
    if req.promotion != _PROMOTION_OK:
        advice = (
            "reconcile the partial release by hand; it is not silently rolled back or re-published"
            if req.promotion == "partial"
            else "this release is already published or being published; no second promotion"
        )
        outcomes.append(
            ("BLOCK", f"promotion state is {req.promotion.replace('_', ' ')}: {advice}")
        )

    worst = max((s for s, _ in outcomes), key=_SEVERITY.__getitem__, default="PASS")
    if worst == "PASS":
        return ReleaseVerdict(
            "PASS", (f"{len(outcomes)} mandatory checks passed on {req.sha}",), tuple(notes)
        )
    return ReleaseVerdict(worst, tuple(r for s, r in outcomes if s != "PASS"), tuple(notes))


# ---------------------------------------------------------------------------
# Golden-capsule receipt (issues #219, #225) -- NOT part of the verdict or the gate.
# No workflow calls this: ``golden-capsule`` in the manifest requires the CI job only.
#
# It answers one question offline: is this ``golden-capsule`` CI artifact evidence about
# THIS release commit? A green job says the walkthrough passed somewhere in a run; the
# receipt check also ties the uploaded bytes to that run and job, and reads what they say.
# It trusts GitHub's run, job and artifact records. The content itself is written by the
# candidate commit's own code and is not signed, and the wheel it exercised is not the
# wheel publish-pypi.yml builds.
# ---------------------------------------------------------------------------
GOLDEN_ARTIFACT = "golden-capsule"
_GOLDEN_PROFILES = ("zero-key", "signed-offline")
_GOLDEN_SCENARIO = "service-incident-v1"
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_MAX_ARCHIVE_BYTES = 5 * 1024 * 1024  # a real receipt is under 20 kB
_MAX_MEMBER_BYTES = 1024 * 1024
#: Verifier result file -> the (sealed, valid) it must report. The zero-key profile is
#: unsealed by design; every deliberately broken copy must be refused.
_GOLDEN_VERIFIER: dict[str, tuple[bool, bool]] = {
    "zero-key/unsafe/verify.json": (False, False),
    "zero-key/corrected/verify.json": (False, False),
    "signed-offline/unsafe/verify.json": (True, True),
    "signed-offline/corrected/verify.json": (True, True),
    "signed-offline/negative/pristine-copy-verify.json": (True, True),
    "signed-offline/negative/tampered-member-verify.json": (True, False),
    "signed-offline/negative/missing-member-verify.json": (True, False),
    "signed-offline/negative/corrupt-signature-verify.json": (True, False),
    "signed-offline/negative/wrong-ca-verify.json": (True, False),
}
_GOLDEN_MEMBERS = frozenset(_GOLDEN_VERIFIER) | {
    f"{profile}/{name}"
    for profile in _GOLDEN_PROFILES
    for name in ("evidence-lab-report.json", "diff.json")
}


def parse_artifacts(payload: Any) -> tuple[dict[str, Any], ...]:
    """Validate an ``/actions/runs/<id>/artifacts`` payload; anything odd raises."""
    artifacts = []
    for raw in _listing(payload, "artifacts"):
        if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
            raise EvidenceError("an artifact has no name")
        if type(raw.get("id")) is not int or not isinstance(raw.get("workflow_run"), dict):
            raise EvidenceError(f"artifact {raw['name']!r}: id or workflow_run malformed")
        artifacts.append(raw)
    return tuple(artifacts)


def _golden_documents(archive: bytes) -> dict[str, dict[str, Any]]:
    """The receipt's JSON members, read in memory: exactly the expected set, bounded."""
    if len(archive) > _MAX_ARCHIVE_BYTES:
        raise EvidenceError(f"archive is larger than {_MAX_ARCHIVE_BYTES} bytes")
    documents: dict[str, dict[str, Any]] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            names = bundle.namelist()
            if sorted(names) != sorted(_GOLDEN_MEMBERS):
                raise EvidenceError(
                    f"unexpected members: missing {sorted(_GOLDEN_MEMBERS - set(names))}, "
                    f"extra {sorted(set(names) - _GOLDEN_MEMBERS)}, {len(names)} entries"
                )
            # upload-artifact deflates; other codecs raise errors of their own on bad input.
            plain = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            if any(info.compress_type not in plain for info in bundle.infolist()):
                raise EvidenceError("a member uses a compression other than stored or deflate")
            for name in names:
                with bundle.open(name) as member:
                    body = member.read(_MAX_MEMBER_BYTES + 1)
                if len(body) > _MAX_MEMBER_BYTES:
                    raise EvidenceError(f"{name} is larger than {_MAX_MEMBER_BYTES} bytes")
                document = json.loads(body)
                if not isinstance(document, dict):
                    raise EvidenceError(f"{name} is not a JSON object")
                documents[name] = document
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, ValueError, RuntimeError) as exc:
        raise EvidenceError(f"unreadable archive: {type(exc).__name__}: {exc}") from exc
    return documents


def _golden_content(
    documents: Mapping[str, dict[str, Any]], req: ReleaseRequest
) -> tuple[str, str] | None:
    """The first thing the receipt says that is not a pass for *req*, or None."""
    for profile in _GOLDEN_PROFILES:
        name = f"{profile}/evidence-lab-report.json"
        report = documents[name]
        source = report.get("source_revision")
        source = source if isinstance(source, dict) else {}
        if source.get("git_head_sha") != req.sha:
            return "INVALID", f"{name} is about commit {source.get('git_head_sha')!r}"
        if source.get("novafabric_version") != req.package_version:
            return "INVALID", f"{name} ran version {source.get('novafabric_version')!r}"
        checks = report.get("checks")
        expected = {
            "schema_revision": report.get("schema_revision") == 2,
            "profile": report.get("profile") == profile,
            "scenario_id": report.get("scenario_id") == _GOLDEN_SCENARIO,
            "status": report.get("status") == "ok",
            "error": "error" in report and report["error"] is None,
            "harness_verdict": report.get("harness_verdict") == "PASS",
            "missing_checks": report.get("missing_checks") == [],
            "checks": isinstance(checks, list)
            and bool(checks)
            and all(isinstance(c, dict) and c.get("as_expected") is True for c in checks),
            "lab_has_uncommitted_changes": source.get("lab_has_uncommitted_changes") is False,
            "require_verified": report.get("require_verified") is (profile == "signed-offline"),
            "proof_requirement_met": report.get("proof_requirement_met")
            is (profile == "signed-offline"),
        }
        wrong = [field for field, ok in expected.items() if not ok]
        if wrong:
            return "BLOCK", f"{name} is not a successful run: {', '.join(wrong)}"
    for name, (sealed, valid) in _GOLDEN_VERIFIER.items():
        result = documents[name]
        if result.get("sealed") is not sealed or result.get("valid") is not valid:
            return "BLOCK", (
                f"{name} reports sealed={result.get('sealed')!r} valid={result.get('valid')!r}, "
                f"expected sealed={sealed} valid={valid}"
            )
    return None


def check_golden_receipt(
    req: ReleaseRequest,
    evidence: Evidence | EvidenceError | None,
    artifacts: Any,
    archive: bytes | None,
    *,
    now: datetime,
) -> tuple[str, str]:
    """(state, reason) for one ``golden-capsule`` artifact as evidence for *req*.

    *evidence* is the ``ci.yml`` runs and jobs on the commit, *artifacts* the raw artifact
    listing of the deciding run and *archive* the downloaded zip. The states are the
    verdict's: PASS, PENDING (the run is not finished or not there yet), BLOCK (missing,
    stale, unsuccessful or unreadable) and INVALID (it is about something else). Missing
    input is never a PASS.
    """
    key = GOLDEN_ARTIFACT
    problems = _identity_problems(req)
    if req.policy_digest != policy_digest(RELEASE_POLICY_V1):
        problems.append("the request does not declare the release policy this check reads")
    if now.utcoffset() is None:
        problems.append("the evaluation time has no timezone")
    if problems:
        return "INVALID", f"{key}: " + "; ".join(problems)
    if evidence is None:
        return "BLOCK", f"{key}: no run evidence was gathered"
    # The manifest's own rules for this check.
    spec = next(s for s in RELEASE_POLICY_V1 if s.key == key)
    state, reason = _evaluate(spec, evidence, req, now)
    if state != "PASS" or isinstance(evidence, EvidenceError):
        return state, reason
    accepted = [r for r in evidence.runs if r["event"] in spec.events]
    run, _ = _deciding_run(spec, accepted, now, req.tagged_at)
    assert run is not None  # noqa: S101 - _evaluate passed on this very run
    jobs = [j for j in evidence.jobs[run["id"]] if j["name"] == GOLDEN_ARTIFACT]
    if len(jobs) != 1:
        return "BLOCK", f"{key}: run {run['id']} lists {len(jobs)} {key!r} jobs"
    job = jobs[0]
    if job["status"] != "completed":  # conclusion=success beside this contradicts itself
        return "BLOCK", f"{key}: run {run['id']}: the {key!r} job is {job['status']!r}"

    try:
        if isinstance(artifacts, EvidenceError):
            raise artifacts
        named = [a for a in parse_artifacts(artifacts) if a["name"] == GOLDEN_ARTIFACT]
        if not named:
            return "BLOCK", f"{key}: run {run['id']} has no {key!r} artifact"
        # Take the upload of the job that passed. The job's own window, not the run's start:
        # "re-run failed jobs" restarts the run but keeps a job that already passed. A job
        # that WAS re-run leaves its earlier artifact listed under the same name.
        start, end = _timestamp(job.get("started_at")), _timestamp(job.get("completed_at"))
        current = [a for a in named if start <= _timestamp(a.get("created_at")) <= end]
        if len(current) != 1:
            return "BLOCK", (
                f"{key}: stale or ambiguous: {len(current)} of {len(named)} {key!r} artifact(s) "
                "were uploaded by the job that passed"
            )
        found = current[0]
        origin = found["workflow_run"]
        repo_id = (run["head_repository"] or {}).get("id")
        if type(repo_id) is not int:
            return "BLOCK", f"{key}: run {run['id']} names no repository id"
        wanted = {
            "id": run["id"],
            "head_sha": req.sha,
            "repository_id": repo_id,
            "head_repository_id": repo_id,
        }
        wrong = [field for field, value in wanted.items() if origin.get(field) != value]
        if wrong:
            return "INVALID", (
                f"{key}: artifact {found['id']} is from another run, commit or repository "
                f"(workflow_run {', '.join(wrong)})"
            )
        if found.get("expired") is not False or _timestamp(found.get("expires_at")) <= now:
            return "BLOCK", f"{key}: stale: artifact {found['id']} has expired"
        digest = found.get("digest")
        if not isinstance(digest, str) or not _DIGEST.match(digest):
            return "BLOCK", f"{key}: artifact {found['id']} records no sha256 digest"
        if not isinstance(archive, bytes):
            why = "was not downloaded" if archive is None else "was read as something not bytes"
            return "BLOCK", f"{key}: artifact {found['id']} {why}"
        actual = "sha256:" + hashlib.sha256(archive).hexdigest()
        if actual != digest:
            return "INVALID", f"{key}: downloaded digest {actual} is not the recorded {digest}"
        failed = _golden_content(_golden_documents(archive), req)
    except EvidenceError as exc:
        return "BLOCK", f"{key}: evidence unavailable: {exc}"
    if failed:
        return failed[0], f"{key}: {failed[1]}"
    return "PASS", f"{key}: artifact {found['id']} ({digest}) of run {run['id']} verified"


# ---------------------------------------------------------------------------
# Gathering facts and evidence from the GitHub API. The dry run prints what the full
# verdict would say about one release tag; it never publishes and fails no release.
# ---------------------------------------------------------------------------

_DRY_RUN_NOTE = (
    "dry run: owner authorization and promotion state are not recorded anywhere yet, "
    "so the request carries no authorization and assumes promotion 'none'"
)


#: Everything that can go wrong while asking GitHub: each is a refusal, never a pass.
_FETCH_ERRORS = (
    EvidenceError,
    OSError,
    ValueError,
    KeyError,
    TypeError,
    http.client.HTTPException,
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _workflow_file(spec: CheckSpec) -> str:
    return spec.workflow_path.rsplit("/", 1)[-1]


def gather_evidence(
    fetch: Fetch, repo: str, sha: str, policy: tuple[CheckSpec, ...]
) -> dict[str, Evidence | EvidenceError]:
    """Runs of every implemented check's workflow on *sha*, with the jobs of each finished run.

    A fetch or validation problem becomes that check's ``EvidenceError`` (a failure,
    never a pass); an unimplemented check is not fetched, since it can never pass.
    """
    out: dict[str, Evidence | EvidenceError] = {}
    for spec in policy:
        if not spec.implemented:
            continue
        try:
            runs = parse_runs(
                fetch(
                    f"/repos/{repo}/actions/workflows/{_workflow_file(spec)}/runs"
                    f"?head_sha={sha}&per_page=100"
                )
            )
            jobs = {
                r["id"]: parse_jobs(
                    fetch(f"/repos/{repo}/actions/runs/{r['id']}/jobs?per_page=100")
                )
                for r in runs
                if r["event"] in spec.events and r["status"] == "completed"
            }
        except EvidenceError as exc:
            out[spec.key] = exc
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
            out[spec.key] = EvidenceError(f"fetch failed: {type(exc).__name__}: {exc}")
        else:
            out[spec.key] = Evidence(runs, jobs)
    return out


def _field(payload: Any, *path: str) -> Any:
    value = payload
    for key in path:
        if not isinstance(value, dict) or key not in value:
            raise EvidenceError(f"API answer has no {'.'.join(path)}")
        value = value[key]
    return value


def gather_request(
    fetch: Fetch,
    repo: str,
    tag: str,
    policy: tuple[CheckSpec, ...],
    *,
    sha: str = "",
    event_name: str = "workflow_dispatch",
    planned: bool = False,
) -> ReleaseRequest:
    """The release facts for *tag*, read from the API (never from the candidate's files).

    *sha* is the commit the caller was started on; empty means the tag's own commit.
    With *planned* the tag does not exist yet and *sha* is the commit it is meant for.
    """
    if planned:
        target: Any = sha
    else:
        ref = fetch(f"/repos/{repo}/git/ref/tags/{tag}")
        target = _field(ref, "object", "sha")
        if _field(ref, "object", "type") == "tag":  # annotated: peel to the commit
            target = _field(fetch(f"/repos/{repo}/git/tags/{target}"), "object", "sha")
    if not isinstance(target, str) or not _FULL_SHA.match(target):
        raise EvidenceError(f"tag {tag} resolves to {target!r}, not a commit id")
    sha = sha or target
    status = _field(fetch(f"/repos/{repo}/compare/{sha}...{DEFAULT_BRANCH}?per_page=1"), "status")
    content = _field(fetch(f"/repos/{repo}/contents/pyproject.toml?ref={sha}"), "content")
    try:
        version = tomllib.loads(base64.b64decode(content).decode())["project"]["version"]
    except (ValueError, KeyError, TypeError, tomllib.TOMLDecodeError) as exc:
        raise EvidenceError(f"cannot read the package version at {sha[:12]}: {exc}") from exc
    digest = policy_digest(policy)
    return ReleaseRequest(
        repository=repo,
        event_name=event_name,
        ref=f"refs/tags/{tag}",
        sha=sha,
        tag_target_sha=target,
        main_vs_sha=status if isinstance(status, str) else None,
        package_version=version if isinstance(version, str) else None,
        policy_digest=digest,
        trusted_policy_digest=digest,
        authorization=None,
        promotion=_PROMOTION_OK,
    )


def dry_run_report(
    policy: tuple[CheckSpec, ...],
    req: ReleaseRequest,
    evidence: Mapping[str, Evidence | EvidenceError],
    *,
    now: datetime,
) -> tuple[ReleaseVerdict, list[str]]:
    """The verdict for *req*, plus one line per check as it stands now.

    A check whose run is still going, or that has no usable run yet, stays ``PENDING``: a
    gate would wait for it, and would turn it into the check's failure only at its timeout.
    """
    lines = [f"release verdict dry run: {req.ref} at {req.sha} (policy {req.policy_digest[:12]})"]
    for problem in _identity_problems(req):
        lines.append(f"  identity INVALID   {problem}")
    for spec in policy:
        state, reason = _evaluate(spec, evidence.get(spec.key), req, now)
        lines.append(f"  {spec.level:<13} {state:<8} {reason}")
    result = decide_release(policy, req, evidence, now=now, waited=0.0, timeout=1.0)
    lines.append(f"  note: {_DRY_RUN_NOTE}")
    lines.append(f"verdict: {result.state} (dry run: nothing is published or blocked)")
    return result, lines


def verdict_dry_run(fetch: Fetch, repo: str, tag: str, *, sha: str = "") -> list[str]:
    """Gather facts and evidence for *tag* and report the verdict, without acting on it."""
    if not _RELEASE_TAG.fullmatch(tag):
        raise EvidenceError(f"tag {tag!r} is not a release tag vX.Y.Z")
    req = gather_request(fetch, repo, tag, RELEASE_POLICY_V1, sha=sha)
    evidence = gather_evidence(fetch, repo, req.sha, RELEASE_POLICY_V1)
    _, lines = dry_run_report(RELEASE_POLICY_V1, req, evidence, now=_utcnow())
    return lines


# ---------------------------------------------------------------------------
# The release gate.
# ---------------------------------------------------------------------------


def enforced_checks(policy: tuple[CheckSpec, ...]) -> tuple[CheckSpec, ...]:
    """What the gate requires: every mandatory check. An unimplemented one blocks."""
    return tuple(s for s in policy if s.level == "mandatory")


def tag_pushed_at(fetch: Fetch, repo: str, tag: str, sha: str) -> datetime:
    """When *tag* was pushed: GitHub's time of the first workflow run that push started."""
    runs = parse_runs(
        fetch(f"/repos/{repo}/actions/runs?head_sha={sha}&event=push&branch={tag}&per_page=100")
    )
    pushes: list[datetime] = [
        r["created"]
        for r in runs
        if r["event"] == "push" and r["head_branch"] == tag and r["head_sha"] == sha
    ]
    if not pushes:
        raise EvidenceError(f"cannot tell when {tag} was pushed: no tag-push run on {sha[:12]}")
    return min(pushes)


def _still_running(spec: CheckSpec, ev: Evidence, req: ReleaseRequest, now: datetime) -> bool:
    """Is the run that decides *spec* one that can still finish?"""
    runs = [r for r in ev.runs if r["event"] in spec.events]
    run, _ = _deciding_run(spec, runs, now, req.tagged_at)
    return run is not None and run["status"] != "completed"


def publish_deadline(
    required: tuple[CheckSpec, ...],
    evidence: Mapping[str, Evidence | EvidenceError],
    req: ReleaseRequest,
    decided: datetime,
) -> datetime:
    """Until when a pass decided at *decided* may be published from.

    GitHub's "Re-run failed jobs" keeps the passed gate job, so the freshness rule is not
    asked again: the publishing jobs compare the clock with this instead. It is when the
    oldest evidence goes stale, but never before the pipeline has had its allowance.
    """
    expiries = []
    for spec in required:
        ev = evidence[spec.key]
        if spec.max_age_s is None or isinstance(ev, EvidenceError):
            continue
        runs = [r for r in ev.runs if r["event"] in spec.events]
        run, _ = _deciding_run(spec, runs, decided, req.tagged_at)
        if run is not None:
            expiries.append(run["created"] + timedelta(seconds=spec.max_age_s))
    floor = decided + _PIPELINE_ALLOWANCE
    return max(min(expiries, default=floor), floor)


def wait_for_release(
    fetch: Fetch,
    repo: str,
    tag: str,
    sha: str,
    *,
    timeout: float,
    grace: float,
    interval: float,
    event_name: str = "push",
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], datetime] | None = None,
) -> Verdict:
    """Pass only when every mandatory check passed for *tag* at *sha*; otherwise fail."""
    if not _RELEASE_TAG.fullmatch(tag):
        return Verdict("fail", f"{tag!r} is not a release tag vX.Y.Z")
    policy = RELEASE_POLICY_V1
    try:
        req = gather_request(fetch, repo, tag, policy, sha=sha, event_name=event_name)
        req = replace(req, tagged_at=tag_pushed_at(fetch, repo, tag, sha))
    except _FETCH_ERRORS as exc:
        return Verdict("fail", f"cannot read the release facts: {type(exc).__name__}: {exc}")
    problems = _identity_problems(req)
    if problems:
        return Verdict("fail", "not a release: " + "; ".join(problems))

    required = enforced_checks(policy)
    evidence: dict[str, Evidence | EvidenceError] = {}
    waiting = required
    start = clock()
    while True:
        # A check that passed is not fetched again, only re-judged: it can still go stale.
        evidence.update(gather_evidence(fetch, repo, sha, waiting))
        waited = clock() - start
        moment = (now or _utcnow)()
        results = [(s, *_evaluate(s, evidence.get(s.key), req, moment)) for s in required]
        report = "\n".join(reason for _, _, reason in results)
        if any(state not in ("PASS", "PENDING") for _, state, _ in results):
            return Verdict("fail", report)
        waiting = tuple(s for s, state, _ in results if state == "PENDING")
        if not waiting:
            return Verdict(
                "pass",
                f"every enforced check passed on {sha}\n{report}",
                publish_deadline(required, evidence, req, moment),
            )
        absent = [
            s
            for s in waiting
            if not _still_running(s, evidence[s.key], req, moment)  # type: ignore[arg-type]
        ]
        if absent and waited >= grace:
            return Verdict("fail", report)
        if waited >= timeout:
            return Verdict("fail", f"gave up after {timeout:.0f}s\n{report}")
        names = ", ".join(s.key for s in waiting)
        print(f"require-green-ci: waiting for {names}; again in {interval:.0f}s", flush=True)
        sleep(interval)


# ---------------------------------------------------------------------------
# The built wheel. Only the tag's own publish-pypi.yml run builds the files that are
# uploaded, so their smoke cannot be evidence from before the tag. Every other channel
# waits for that one job instead: no second build, no second verdict.
# ---------------------------------------------------------------------------
WHEEL_SMOKE_WORKFLOW = "publish-pypi.yml"
WHEEL_SMOKE_JOB = "Smoke the built wheel"


def _wheel_smoke(fetch: Fetch, repo: str, tag: str, sha: str) -> tuple[str, str]:
    """(``pass`` | ``fail`` | ``wait`` | ``absent``, why) for the smoke of *tag* at *sha*."""
    listing = fetch(
        f"/repos/{repo}/actions/workflows/{WHEEL_SMOKE_WORKFLOW}/runs?head_sha={sha}&per_page=100"
    )
    runs = [
        r
        for r in parse_runs(listing)
        if r["head_sha"] == sha
        and r["head_branch"] == tag
        and r["event"] in ("push", "workflow_dispatch")
        and r["path"] == f"{_WF}{WHEEL_SMOKE_WORKFLOW}"
        and (r["head_repository"] or {}).get("full_name") == CANONICAL_REPO
    ]
    if not runs:
        return "absent", f"no {WHEEL_SMOKE_WORKFLOW} run of {tag} on {sha[:12]}"
    latest = _newest(runs)
    url = latest.get("html_url", f"run {latest['id']}")
    jobs = parse_jobs(fetch(f"/repos/{repo}/actions/runs/{latest['id']}/jobs?per_page=100"))
    smoke = [j for j in jobs if j["name"] == WHEEL_SMOKE_JOB]
    # Every job of the name: a green one must not hide a failed one.
    bad = [j for j in smoke if j["status"] == "completed" and j["conclusion"] != "success"]
    if bad:
        return "fail", f"{WHEEL_SMOKE_JOB!r} concluded {bad[0]['conclusion']!r}: {url}"
    if smoke and all(j["status"] == "completed" for j in smoke):
        return "pass", f"{WHEEL_SMOKE_JOB!r} passed for {tag}: {url}"
    if latest["status"] == "completed":
        return "fail", f"the run ended without a successful {WHEEL_SMOKE_JOB!r}: {url}"
    return "wait", f"{WHEEL_SMOKE_JOB!r} has not finished: {url}"


def wait_for_wheel_smoke(
    fetch: Fetch,
    repo: str,
    tag: str,
    sha: str,
    *,
    timeout: float,
    grace: float,
    interval: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Verdict:
    """Pass only when the wheel built for *tag* at *sha* was installed and run successfully."""
    if not _RELEASE_TAG.fullmatch(tag):
        return Verdict("fail", f"{tag!r} is not a release tag vX.Y.Z")
    start = clock()
    while True:
        try:
            state, why = _wheel_smoke(fetch, repo, tag, sha)
        except _FETCH_ERRORS as exc:
            return Verdict("fail", f"cannot read the wheel smoke: {type(exc).__name__}: {exc}")
        waited = clock() - start
        if state in ("pass", "fail"):
            return Verdict(state, why)
        if state == "absent" and waited >= grace:
            return Verdict("fail", why)
        if waited >= timeout:
            return Verdict("fail", f"gave up after {timeout:.0f}s: {why}")
        print(f"require-green-ci: {why}; checking again in {interval:.0f}s", flush=True)
        sleep(interval)


def pre_tag_report(fetch: Fetch, repo: str, tag: str, sha: str) -> tuple[bool, list[str]]:
    """Would the gate accept *tag* on *sha* if it were pushed now? Asks before the tag exists."""
    if not _RELEASE_TAG.fullmatch(tag):
        raise EvidenceError(f"tag {tag!r} is not a release tag vX.Y.Z")
    if not _FULL_SHA.match(sha):
        raise EvidenceError(f"--sha {sha!r} is not a full 40-hex commit id")
    req = gather_request(fetch, repo, tag, RELEASE_POLICY_V1, sha=sha, planned=True)
    required = enforced_checks(RELEASE_POLICY_V1)
    evidence = gather_evidence(fetch, repo, sha, required)
    problems = _identity_problems(req)
    lines = [f"pre-tag check: {tag} at {sha}", *(f"  INVALID  {p}" for p in problems)]
    ready = not problems
    for spec in required:
        state, reason = _evaluate(spec, evidence.get(spec.key), req, _utcnow())
        ready = ready and state == "PASS"
        lines.append(f"  {state:<8} {reason}")
    lines.append(
        "ready to tag: every enforced check passed; push the tag before the evidence is 24h old"
        if ready
        else "do not tag yet: the release gate needs every line above to be PASS"
    )
    return ready, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fail unless every mandatory release check passed on this commit."
    )
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--sha", default=os.environ.get("GITHUB_SHA", ""))
    parser.add_argument("--ref", default=os.environ.get("GITHUB_REF", ""))
    parser.add_argument("--workflow", default="ci.yml", help="the workflow --ci-only asks about")
    parser.add_argument("--timeout", type=float, default=100 * 60)
    parser.add_argument("--grace", type=float, default=5 * 60)
    parser.add_argument("--interval", type=float, default=60)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--ci-only",
        action="store_true",
        help="only require ci.yml; for a run that publishes nothing (refused on a tag)",
    )
    mode.add_argument(
        "--wheel-smoke",
        action="store_true",
        help="on a release tag: wait until publish-pypi.yml ran the wheel it built",
    )
    mode.add_argument(
        "--pre-tag",
        metavar="TAG",
        default=None,
        help="before tagging: would the gate accept TAG (vX.Y.Z) on --sha now? exit 0 or 1",
    )
    mode.add_argument(
        "--verdict-dry-run",
        metavar="TAG",
        default=None,
        help="report what the full release verdict says about TAG (vX.Y.Z); "
        "report only: it never publishes and exits 0 whatever the verdict",
    )
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN", "")
    if args.pre_tag is not None:
        if not (args.repo and args.sha and token):
            print("require-green-ci: need --repo, --sha and GITHUB_TOKEN", file=sys.stderr)
            return 2
        try:
            ready, lines = pre_tag_report(_github_fetch(token), args.repo, args.pre_tag, args.sha)
        except _FETCH_ERRORS as exc:
            print(
                f"require-green-ci: pre-tag check could not gather facts: "
                f"{type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            return 2
        print("\n".join(lines))
        return 0 if ready else 1

    if args.verdict_dry_run is not None:
        if not (args.repo and token):
            print("require-green-ci: need --repo and GITHUB_TOKEN", file=sys.stderr)
            return 2
        try:
            # The tag's own commit is the candidate: the dry run is dispatched from main
            # (the trusted evaluator), so GITHUB_SHA is not the release commit.
            lines = verdict_dry_run(_github_fetch(token), args.repo, args.verdict_dry_run)
        except _FETCH_ERRORS as exc:
            print(
                f"require-green-ci: dry run could not gather facts: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            return 2
        report = "\n".join(lines)
        print(report)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            try:
                with open(summary, "a", encoding="utf-8") as fh:
                    fh.write(f"```\n{report}\n```\n")
            except OSError as exc:  # the report is already in the log
                print(f"require-green-ci: job summary not written: {exc}", file=sys.stderr)
        return 0

    if not (args.repo and args.sha and token):
        print("require-green-ci: need --repo, --sha and GITHUB_TOKEN", file=sys.stderr)
        return 2

    on_tag = args.ref.startswith("refs/tags/")
    if args.wheel_smoke:
        tag_ref = _TAG_REF.match(args.ref)
        result = (
            wait_for_wheel_smoke(
                _github_fetch(token),
                args.repo,
                tag_ref.group(1),
                args.sha,
                timeout=args.timeout,
                grace=args.grace,
                interval=args.interval,
            )
            if tag_ref
            else Verdict("fail", f"ref {args.ref!r} is not a release tag refs/tags/vX.Y.Z")
        )
    elif args.ci_only and not on_tag:
        result = wait_for_green(
            _github_fetch(token),
            args.repo,
            args.sha,
            workflow=args.workflow,
            timeout=args.timeout,
            grace=args.grace,
            interval=args.interval,
        )
    elif on_tag and not args.ci_only:
        result = wait_for_release(
            _github_fetch(token),
            args.repo,
            args.ref.removeprefix("refs/tags/"),
            args.sha,
            event_name=os.environ.get("GITHUB_EVENT_NAME") or "push",
            timeout=args.timeout,
            grace=args.grace,
            interval=args.interval,
        )
    else:
        result = Verdict(
            "fail",
            f"ref {args.ref!r}: only a release tag refs/tags/vX.Y.Z may publish, "
            "and a tag is never checked with --ci-only",
        )
    if result.state == "pass":
        print(f"require-green-ci: {result.message}")
        output = os.environ.get("GITHUB_OUTPUT")
        if output and result.publish_before is not None:
            # Not guarded: a deadline that cannot be recorded fails the gate.
            with open(output, "a", encoding="utf-8") as fh:
                fh.write(f"publish-before={int(result.publish_before.timestamp())}\n")
        return 0
    print(f"::error title=Release blocked::{result.message}".replace("\n", "%0A"))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
