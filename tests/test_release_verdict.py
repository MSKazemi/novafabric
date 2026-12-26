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

"""Offline tests for the release verdict and its report-only dry run.

The release gate (tests/test_release_gate.py) enforces the mandatory checks that exist; the
full decision tested here also blocks on unbuilt checks, authorization and promotion state.

The decision is a pure function over fake GitHub API payloads: no network, no publish.
Its anchor case is the real v0.109.0 release, where ``CI`` passed on the release commit,
``Collector CI`` failed there (its ``govulncheck`` job), and the four publishing
workflows still ran because the gate looked at ``ci.yml`` only. The run records below are
copied from the GitHub API (run ids, conclusions, SHA, timestamps).
"""

from __future__ import annotations

import dataclasses
import importlib.util
import inspect
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from _public_tree import tracked_paths

REPO = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "require_green_ci_verdict", REPO / "scripts" / "require_green_ci.py"
)
assert _spec and _spec.loader
gate = importlib.util.module_from_spec(_spec)
sys.modules["require_green_ci_verdict"] = gate
_spec.loader.exec_module(gate)

CANON = "MSKazemi/novafabric"
SHA = "9b7b31b9d54af55308f9c6b5b3b07304d8a9e5ed"  # the real v0.109.0 release commit
OTHER_SHA = "f08ed3ce34b6e3e03481e40a7747d4bc16f64a45"
TAG = "v0.109.0"
NOW = datetime(2026, 11, 22, 17, 0, 0, tzinfo=UTC)
TIMEOUT = 6000.0

# --- real run records (GitHub API, 2026-11-22) ---------------------------------------
REAL = {
    # key: (run id, workflow path, head_branch, conclusion, created_at)
    "ci": (45044063266, ".github/workflows/ci.yml", "main", "success", "2026-11-22T16:28:52Z"),
    "collector-ci": (
        45046197086,
        ".github/workflows/collector-ci.yml",
        TAG,
        "failure",
        "2026-11-22T16:51:59Z",
    ),
    "pip-audit": (
        45044063380,
        ".github/workflows/pip-audit.yml",
        "main",
        "success",
        "2026-11-22T16:28:52Z",
    ),
    "license-policy": (
        45044063291,
        ".github/workflows/license-policy.yml",
        "main",
        "success",
        "2026-11-22T16:28:52Z",
    ),
    "metadata-store-security-gate": (
        45044063259,
        ".github/workflows/metadata_store_security_gate.yml",
        "main",
        "success",
        "2026-11-22T16:28:52Z",
    ),
}
REAL_JOBS = {
    "ci": [
        ("seal-latency-gate", "success"),
        ("lint", "success"),
        *[(f"unit ({i}/6)", "success") for i in range(1, 7)],
        ("typecheck", "success"),
        ("capture-overhead-gate", "success"),
        ("web", "success"),
        ("integration", "success"),
        ("coverage", "success"),
    ],
    "collector-ci": [
        ("Spec Corpus Validation", "success"),
        ("Lint", "success"),
        ("Unit Tests", "success"),
        ("Vulnerability Scan", "failure"),
        ("Build Artifacts", "success"),
        ("Security Scan", "success"),
    ],
    "pip-audit": [("pip-audit (locked deps)", "success")],
    "license-policy": [("license policy (ADR-0024)", "success")],
    "metadata-store-security-gate": [("MetadataStore Security Gate", "success")],
}


def run(
    rid: int,
    path: str,
    *,
    branch: str = "main",
    event: str = "push",
    conclusion: str | None = "success",
    status: str = "completed",
    created: str = "2026-11-22T16:28:52Z",
    sha: str = SHA,
    repo: str = CANON,
    attempt: int = 1,
) -> dict[str, Any]:
    return {
        "id": rid,
        "status": status,
        "conclusion": conclusion,
        "created_at": created,
        "run_attempt": attempt,
        "head_sha": sha,
        "head_branch": branch,
        "event": event,
        "path": path,
        "head_repository": {"full_name": repo},
        "html_url": f"https://github.com/{CANON}/actions/runs/{rid}",
    }


def job(name: str, conclusion: str | None = "success", status: str = "completed") -> dict[str, Any]:
    return {"name": name, "status": status, "conclusion": conclusion}


def evidence(runs: list[dict[str, Any]], jobs: dict[int, list[dict[str, Any]]]) -> Any:
    return gate.Evidence(
        runs=gate.parse_runs({"total_count": len(runs), "workflow_runs": runs}),
        jobs={rid: gate.parse_jobs({"total_count": len(j), "jobs": j}) for rid, j in jobs.items()},
    )


def request(policy: Any = None, **over: Any) -> Any:
    """A valid release request bound to *policy* (default: the all-implemented test policy)."""
    digest = gate.policy_digest(POLICY if policy is None else policy)
    base: dict[str, Any] = {
        "repository": CANON,
        "event_name": "push",
        "ref": f"refs/tags/{TAG}",
        "sha": SHA,
        "tag_target_sha": SHA,
        "main_vs_sha": "ahead",  # compare(base=sha, head=main): main contains the release commit
        "package_version": "0.109.0",
        "policy_digest": digest,
        "trusted_policy_digest": digest,
        "authorization": {"tag": TAG, "sha": SHA, "policy_digest": digest, "approved_by": "owner"},
        "promotion": "none",
    }
    base.update(over)
    return gate.ReleaseRequest(**base)


def implemented(policy: Any) -> tuple[Any, ...]:
    """The design manifest with every placeholder check treated as implemented."""
    return tuple(dataclasses.replace(s, implemented=True) for s in policy)


def event_of(spec: Any) -> str:
    """A push where the check accepts one; a manual run where it does not."""
    return "push" if "push" in spec.events else "workflow_dispatch"


def world(policy: Any, **per_key: Any) -> dict[str, Any]:
    """All-green evidence for every mandatory and informational check of *policy*."""
    out: dict[str, Any] = {}
    rid = 1000
    for spec in policy:
        rid += 1
        job_names = list(spec.required_jobs) or [spec.key]
        branch = "main"
        r = run(rid, spec.workflow_path, branch=branch, event=event_of(spec))
        out[spec.key] = evidence([r], {rid: [job(n) for n in job_names]})
    out.update(per_key)
    return out


POLICY = implemented(gate.RELEASE_POLICY_V1)


def decide(
    req: Any = None,
    ev: Any = None,
    *,
    policy: Any = None,
    waited: float = 0.0,
    now: datetime = NOW,
) -> Any:
    pol = POLICY if policy is None else policy
    return gate.decide_release(
        pol,
        req if req is not None else request(pol),
        ev if ev is not None else world(pol),
        now=now,
        waited=waited,
        timeout=TIMEOUT,
    )


def spec_of(key: str, policy: Any = POLICY) -> Any:
    return next(s for s in policy if s.key == key)


def replace_run(key: str, policy: Any = POLICY, **over: Any) -> Any:
    """Evidence for *key* with the all-green run replaced by overrides."""
    spec = spec_of(key, policy)
    job_names = list(spec.required_jobs) or [spec.key]
    r = run(2000, spec.workflow_path, **{"event": event_of(spec), **over})
    return evidence([r], {2000: [job(n) for n in job_names]})


# ============================ 1. positive ===========================================


def test_01_all_mandatory_checks_green_on_the_exact_sha_pass() -> None:
    v = decide()
    assert v.state == "PASS", v.reasons
    assert v.authorizes is True


def test_01b_an_unimplemented_check_never_passes() -> None:
    ghost = gate.CheckSpec(
        "ghost", ".github/workflows/ghost.yml", implemented=False, owner_issue="#1"
    )
    policy = (*gate.RELEASE_POLICY_V1, ghost)
    v = decide(policy=policy)
    assert v.state != "PASS" and v.authorizes is False
    assert any("ghost: mandatory check is not implemented" in r for r in v.reasons)


# ============================ 2. the historical incident ============================


def _historical_runs() -> dict[str, Any]:
    ev: dict[str, Any] = {}
    for key, (rid, path, branch, conclusion, created) in REAL.items():
        r = run(rid, path, branch=branch, conclusion=conclusion, created=created)
        ev[key] = evidence([r], {rid: [job(n, c) for n, c in REAL_JOBS[key]]})
    return ev  # no npm-audit run existed on this SHA (path-filtered); none is fabricated


def test_02_the_current_ci_only_decision_accepts_the_real_v0_109_0_commit() -> None:
    ci_only = [
        {
            "id": 45044063266,
            "status": "completed",
            "conclusion": "success",
            "created_at": "2026-11-22T16:28:52Z",
            "html_url": f"https://github.com/{CANON}/actions/runs/45044063266",
        }
    ]
    assert gate.verdict(ci_only, waited=0, grace=300).state == "pass"  # the real gap


#: The checks that exist today, with `ci`'s job list as the v0.109.0 commit had it: `ci.yml`
#: gained `golden-capsule` (#225), `browser-gates` (#421), `sdk-ts` and `ci-ok` later, and REAL_JOBS
#: records the real run, so the replay drops those jobs from the spec instead of inventing job
#: records the run never had.
_JOBS_ADDED_AFTER_V0_109_0 = frozenset({"golden-capsule", "browser-gates", "sdk-ts", "ci-ok"})
HIST = tuple(
    dataclasses.replace(
        s, required_jobs=tuple(j for j in s.required_jobs if j not in _JOBS_ADDED_AFTER_V0_109_0)
    )
    if s.key == "ci"
    else s
    for s in gate.RELEASE_POLICY_V1
    if s.key in REAL or s.key == "npm-audit" or s.level == "informational"
)


def test_02b_the_proposed_decision_rejects_the_same_commit_naming_the_failed_job() -> None:
    v = decide(request(HIST), _historical_runs(), policy=HIST, waited=0)
    assert v.state == "FAIL"
    assert any("collector-ci" in r and "Vulnerability Scan" in r for r in v.reasons)
    assert any("45046197086" in r for r in v.reasons)  # cites the evidence run
    assert v.authorizes is False


def test_02c_collector_failure_is_not_forgiven_by_the_other_green_checks() -> None:
    assert decide(request(HIST), _historical_runs(), policy=HIST).state != "PASS"


def test_02d_even_with_collector_green_the_real_commit_lacked_npm_audit_evidence() -> None:
    """npm-audit is path-filtered and never ran on the release SHA: a second, honest gap."""
    ev = _historical_runs()
    rid, path, branch, _, created = REAL["collector-ci"]
    ev["collector-ci"] = evidence(
        [run(rid, path, branch=branch, created=created)],
        {rid: [job(n) for n, _ in REAL_JOBS["collector-ci"]]},
    )
    assert decide(request(HIST), ev, policy=HIST, waited=0).state == "PENDING"
    final = decide(request(HIST), ev, policy=HIST, waited=TIMEOUT)
    assert final.state == "FAIL" and any("npm-audit" in r for r in final.reasons)


def test_02e_the_current_manifest_requires_the_browser_gate_the_real_ci_run_lacked() -> None:
    """`browser-gates` is a required ci.yml job now (#421); a ci run without it never passes."""
    current = tuple(s for s in gate.RELEASE_POLICY_V1 if s.implemented)
    assert "browser-gates" in spec_of("ci", current).required_jobs
    v = decide(request(current), _historical_runs(), policy=current, waited=0)
    assert any("required job 'browser-gates' is missing" in r for r in v.reasons), v.reasons


@pytest.mark.parametrize("job_name", ["ci-ok", "golden-capsule"])
def test_02f_the_current_manifest_requires_every_later_ci_job(job_name: str) -> None:
    """`ci-ok` (the one ci.yml check to require) and `golden-capsule` are required ci.yml
    jobs now; a ci run without either never passes."""
    current = tuple(s for s in gate.RELEASE_POLICY_V1 if s.implemented)
    assert job_name in spec_of("ci", current).required_jobs
    v = decide(request(current), _historical_runs(), policy=current, waited=0)
    assert any(f"required job '{job_name}' is missing" in r for r in v.reasons), v.reasons


def test_02g_the_ci_entry_names_every_ci_yml_job() -> None:
    """Every job of ci.yml is a required job of the ``ci`` entry (matrix jobs by shard name)."""
    import yaml

    names = {n.split(" (", 1)[0] for n in spec_of("ci").required_jobs}
    jobs = set(yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())["jobs"])
    assert names == jobs, f"missing: {sorted(jobs - names)}; unknown: {sorted(names - jobs)}"


# ============================ 3-4. audit checks =====================================


def test_03_a_failing_pip_audit_blocks_the_release() -> None:
    ev = world(POLICY, **{"pip-audit": replace_run("pip-audit", conclusion="failure")})
    v = decide(ev=ev)
    assert v.state == "FAIL"
    assert any("pip-audit" in r for r in v.reasons)


def test_04_an_expired_npm_waiver_fails_the_release() -> None:
    spec = spec_of("npm-audit")
    jobs = [job(n) for n in spec.required_jobs[:-1]] + [job(spec.required_jobs[-1], "failure")]
    r = run(2001, spec.workflow_path, conclusion="failure")
    ev = world(POLICY, **{"npm-audit": evidence([r], {2001: jobs})})
    v = decide(ev=ev)
    assert v.state == "FAIL"
    assert any("npm-audit" in x for x in v.reasons)


def _tracked_npm_trees(repo: Path = REPO) -> list[str]:
    """Every directory of the published repository that has a tracked npm lockfile.

    ``tests/_public_tree.py`` drops what a checkout tracks but never publishes; in a
    public clone that is nothing.
    """
    lockfiles = tracked_paths(repo, "*package-lock.json")
    return sorted(str(Path(p).parent) for p in lockfiles)


NPM_TREES = _tracked_npm_trees()


def test_04d_the_manifest_requires_one_npm_audit_job_per_tracked_lockfile() -> None:
    assert NPM_TREES, "no tracked lockfile found: the listing is broken"
    spec = spec_of("npm-audit", gate.RELEASE_POLICY_V1)
    assert sorted(spec.required_jobs) == [f"npm-audit ({tree})" for tree in NPM_TREES]


@pytest.mark.parametrize(
    ("allow", "expected"),
    [
        # A public clone carries no classification: every tracked lockfile needs a job.
        (None, ["notes/spike", "web", "web/added"]),
        # A checkout that also tracks unpublished files: only what is published does,
        # including a lockfile newly added under a published directory.
        ("web\n", ["web", "web/added"]),
    ],
)
def test_04h_the_npm_trees_are_those_of_the_published_files(
    tmp_path: Path, allow: str | None, expected: list[str]
) -> None:
    for tree in ("web", "web/added", "notes/spike"):
        (tmp_path / tree).mkdir(parents=True, exist_ok=True)
        (tmp_path / tree / "package-lock.json").write_text("{}", encoding="utf-8")
    if allow is not None:
        (tmp_path / ".dualgit").mkdir()
        (tmp_path / ".dualgit" / "public.allow").write_text(allow, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A", "-f"], cwd=tmp_path, check=True)
    assert _tracked_npm_trees(tmp_path) == expected


def _npm_world(jobs: list[dict[str, Any]], **over: Any) -> dict[str, Any]:
    r = run(2002, spec_of("npm-audit").workflow_path, **over)
    return world(POLICY, **{"npm-audit": evidence([r], {2002: jobs})})


@pytest.mark.parametrize("tree", NPM_TREES)
@pytest.mark.parametrize(
    "outcome", ["absent", "failure", "skipped", "cancelled", "timed_out", "unfinished"]
)
def test_04e_no_npm_tree_can_pass_without_its_own_green_job(tree: str, outcome: str) -> None:
    name = f"npm-audit ({tree})"
    jobs = [job(f"npm-audit ({other})") for other in NPM_TREES if other != tree]
    if outcome == "unfinished":
        jobs.append(job(name, None, status="in_progress"))
    elif outcome != "absent":
        jobs.append(job(name, outcome))
    v = decide(ev=_npm_world(jobs))
    assert v.state != "PASS"
    assert any(name in reason for reason in v.reasons), v.reasons


def test_04f_stale_npm_audit_evidence_with_every_tree_green_does_not_pass() -> None:
    jobs = [job(f"npm-audit ({tree})") for tree in NPM_TREES]
    old = (NOW - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    v = decide(ev=_npm_world(jobs, created=old), waited=TIMEOUT + 1)
    assert v.state != "PASS" and any("npm-audit" in reason for reason in v.reasons)


def test_04g_every_tree_green_and_fresh_passes() -> None:
    """The control for 04e and 04f: the same world with nothing wrong is a PASS."""
    assert decide(ev=_npm_world([job(f"npm-audit ({tree})") for tree in NPM_TREES])).state == "PASS"


def test_04b_the_verdict_has_no_waiver_input_a_waiver_lives_inside_the_check() -> None:
    params = inspect.signature(gate.decide_release).parameters
    assert not [p for p in params if "waive" in p.lower() or "ignore" in p.lower()]
    assert not [f.name for f in dataclasses.fields(gate.CheckSpec) if "waive" in f.name.lower()]


@pytest.mark.parametrize(
    "conclusion", ["cancelled", "timed_out", "skipped", "neutral", "action_required", "stale", None]
)
def test_04c_every_completed_conclusion_but_success_fails_a_mandatory_check(
    conclusion: str | None,
) -> None:
    ev = world(POLICY, **{"collector-ci": replace_run("collector-ci", conclusion=conclusion)})
    v = decide(ev=ev)
    assert v.state == "FAIL" and any("collector-ci" in r for r in v.reasons)


# ============================ 5-9. evidence selection ===============================


def test_05_a_missing_required_run_is_pending_then_a_blocking_failure() -> None:
    ev = world(POLICY)
    del ev["npm-audit"]
    early = decide(ev=ev, waited=10)
    assert early.state == "PENDING" and early.authorizes is False
    late = decide(ev=ev, waited=TIMEOUT)
    assert late.state == "FAIL"
    assert any("npm-audit" in r and "timed out" in r for r in late.reasons)


def test_05b_an_unfinished_run_is_pending_then_failure_at_the_timeout() -> None:
    running = replace_run("ci", status="in_progress", conclusion=None)
    ev = world(POLICY, ci=running)
    assert decide(ev=ev, waited=1).state == "PENDING"
    assert decide(ev=ev, waited=TIMEOUT).state == "FAIL"


def test_06_a_green_run_from_a_different_sha_is_invalid_evidence() -> None:
    ev = world(POLICY, ci=replace_run("ci", sha=OTHER_SHA))
    v = decide(ev=ev)
    assert v.state == "INVALID"
    assert any("different SHA" in r or "another SHA" in r for r in v.reasons)


def test_07_an_earlier_success_followed_by_a_failed_latest_attempt_fails() -> None:
    spec = spec_of("ci")
    names = list(spec.required_jobs)
    old = run(1, spec.workflow_path, created="2026-11-22T16:00:00Z")
    new = run(2, spec.workflow_path, created="2026-11-22T16:30:00Z", conclusion="failure")
    ev = world(
        POLICY,
        ci=evidence([old, new], {1: [job(n) for n in names], 2: [job(n) for n in names]}),
    )
    assert decide(ev=ev).state == "FAIL"


def test_08_a_same_sha_successful_rerun_after_a_failed_attempt_is_eligible() -> None:
    spec = spec_of("ci")
    names = list(spec.required_jobs)
    failed = run(1, spec.workflow_path, created="2026-11-22T16:00:00Z", conclusion="failure")
    rerun = run(2, spec.workflow_path, created="2026-11-22T16:30:00Z", attempt=2)
    ev = world(
        POLICY,
        ci=evidence(
            [failed, rerun], {1: [job(n, "failure") for n in names], 2: [job(n) for n in names]}
        ),
    )
    v = decide(ev=ev)
    assert v.state == "PASS", v.reasons


def test_09_a_required_job_skipped_unexpectedly_fails() -> None:
    spec = spec_of("ci")
    names = list(spec.required_jobs)
    jobs = [job(n, "skipped" if n == "integration" else "success") for n in names]
    r = run(2000, spec.workflow_path)
    ev = world(POLICY, ci=evidence([r], {2000: jobs}))
    v = decide(ev=ev)
    assert v.state == "FAIL"
    assert any("integration" in x and "skipped" in x for x in v.reasons)


def test_09b_a_green_run_that_lacks_a_required_job_fails() -> None:
    spec = spec_of("ci")
    names = [n for n in spec.required_jobs if n != "coverage"]
    r = run(2000, spec.workflow_path)
    ev = world(POLICY, ci=evidence([r], {2000: [job(n) for n in names]}))
    v = decide(ev=ev)
    assert v.state == "FAIL" and any("coverage" in x for x in v.reasons)


def test_09c_an_extra_unexpected_failed_job_in_a_green_looking_run_fails() -> None:
    spec = spec_of("ci")
    names = list(spec.required_jobs)
    r = run(2000, spec.workflow_path)
    jobs = [job(n) for n in names] + [job("surprise", "failure")]
    ev = world(POLICY, ci=evidence([r], {2000: jobs}))
    assert decide(ev=ev).state == "FAIL"


# ============================ 10-12. release identity ===============================


def test_10_a_dispatch_from_an_arbitrary_branch_is_invalid() -> None:
    v = decide(request(event_name="workflow_dispatch", ref="refs/heads/feature/x"))
    assert v.state == "INVALID"
    assert any("tag" in r for r in v.reasons)


def test_10b_a_dispatch_from_the_trusted_tag_is_not_rejected_for_being_a_dispatch() -> None:
    v = decide(request(event_name="workflow_dispatch"))
    assert v.state == "PASS", v.reasons


def test_10c_a_release_cannot_be_driven_by_a_schedule_event() -> None:
    assert decide(request(event_name="schedule")).state == "INVALID"


@pytest.mark.parametrize("status", ["diverged", "behind", None, "weird"])
def test_11_a_tag_not_on_trusted_main_ancestry_is_invalid(status: str | None) -> None:
    v = decide(request(main_vs_sha=status))
    assert v.state == "INVALID"
    assert any("main" in r for r in v.reasons)


def test_11b_main_itself_as_the_release_commit_is_accepted() -> None:
    assert decide(request(main_vs_sha="identical")).state == "PASS"


def test_11c_a_tag_that_resolves_to_a_different_commit_is_invalid() -> None:
    assert decide(request(tag_target_sha=OTHER_SHA)).state == "INVALID"
    assert decide(request(tag_target_sha=None)).state == "INVALID"


def test_11d_package_version_must_match_the_tag() -> None:
    assert decide(request(package_version="0.108.0")).state == "INVALID"
    assert decide(request(package_version=None)).state == "INVALID"


@pytest.mark.parametrize(
    "ref", ["refs/tags/latest", "refs/tags/v1", "refs/tags/v0.109", "v0.109.0"]
)
def test_11e_only_a_semver_release_tag_ref_is_a_release(ref: str) -> None:
    assert decide(request(ref=ref)).state == "INVALID"


@pytest.mark.parametrize("sha", ["", "9b7b31b", "Z" * 40, SHA.upper()])
def test_11f_the_approved_sha_must_be_a_full_lowercase_sha(sha: str) -> None:
    assert decide(request(sha=sha, tag_target_sha=sha)).state == "INVALID"


def test_12_the_wrong_source_repository_is_invalid() -> None:
    assert decide(request(repository="someone-else/novafabric")).state == "INVALID"


def test_12b_evidence_from_a_fork_repository_is_invalid() -> None:
    ev = world(POLICY, ci=replace_run("ci", repo="attacker/novafabric"))
    assert decide(ev=ev).state == "INVALID"


def test_12c_a_run_from_an_unexpected_workflow_file_is_invalid_evidence() -> None:
    ev = world(
        POLICY, ci=evidence([run(2000, ".github/workflows/evil.yml")], {2000: [job("lint")]})
    )
    assert decide(ev=ev).state == "INVALID"


def test_12d_a_candidate_cannot_supply_its_own_policy() -> None:
    weaker = tuple(s for s in POLICY if s.key != "collector-ci")
    req = request(weaker, trusted_policy_digest=gate.policy_digest(POLICY))
    v = decide(req, world(weaker), policy=weaker)
    assert v.state == "INVALID"
    assert any("policy" in r for r in v.reasons)


def test_12e_the_policy_actually_evaluated_must_be_the_one_the_request_declares() -> None:
    """Declared and trusted digests agree, but a different manifest is passed in: INVALID."""
    weaker = tuple(s for s in POLICY if s.key != "collector-ci")
    v = decide(request(POLICY), world(weaker), policy=weaker)
    assert v.state == "INVALID"
    assert any("not the one the request declares" in r for r in v.reasons)


def test_12f_a_malformed_sha_is_rejected_by_identity_alone() -> None:
    """No evidence at all, so only the identity rule can produce INVALID here."""
    for bad in ("", "9b7b31b", "Z" * 40, SHA.upper(), SHA + "0"):
        v = decide(request(sha=bad, tag_target_sha=bad), {})
        assert v.state == "INVALID", bad


# ============================ 13. authorization =====================================


def test_13_missing_release_authorization_blocks() -> None:
    v = decide(request(authorization=None))
    assert v.state == "BLOCK"
    assert any("authorization" in r for r in v.reasons)


@pytest.mark.parametrize(
    "auth",
    [
        {"tag": "v0.108.0", "sha": SHA, "approved_by": "owner"},
        {"tag": TAG, "sha": OTHER_SHA, "approved_by": "owner"},
        {"tag": TAG, "sha": SHA, "approved_by": ""},
        {"tag": TAG, "sha": SHA},
    ],
)
def test_13b_an_authorization_for_something_else_blocks(auth: dict[str, Any]) -> None:
    auth = {"policy_digest": gate.policy_digest(POLICY), **auth}
    assert decide(request(authorization=auth)).state == "BLOCK"


def test_13c_an_authorization_for_another_policy_version_blocks() -> None:
    auth = {"tag": TAG, "sha": SHA, "approved_by": "owner", "policy_digest": "0" * 64}
    assert decide(request(authorization=auth)).state == "BLOCK"


# ============================ 14-16. candidate-artifact gates =======================


def test_14_a_failed_oci_candidate_scan_blocks() -> None:
    ev = world(
        POLICY, **{"oci-candidate-scan": replace_run("oci-candidate-scan", conclusion="failure")}
    )
    v = decide(ev=ev)
    assert v.state == "BLOCK" and any("oci-candidate-scan" in r for r in v.reasons)


def test_15_a_failed_helm_validation_blocks() -> None:
    ev = world(
        POLICY,
        **{"helm-candidate-smoke": replace_run("helm-candidate-smoke", conclusion="failure")},
    )
    assert decide(ev=ev).state == "BLOCK"


def test_16_missing_golden_capsule_evidence_blocks_once_the_wait_is_over() -> None:
    ev = world(POLICY)
    del ev["golden-capsule"]
    assert decide(ev=ev, waited=1).state == "PENDING"
    final = decide(ev=ev, waited=TIMEOUT)
    assert final.state == "BLOCK"
    assert any("golden-capsule" in r for r in final.reasons)


def test_16b_a_green_ci_run_without_the_golden_job_does_not_satisfy_golden() -> None:
    """The golden check is the named job: a CI run that merely lacks it is not evidence."""
    spec = spec_of("golden-capsule")
    r = run(2002, spec.workflow_path)
    ev = world(POLICY, **{"golden-capsule": evidence([r], {2002: [job("lint")]})})
    assert decide(ev=ev, waited=TIMEOUT).state in {"BLOCK", "FAIL"}


# ============================ 17. evidence acquisition failures ======================


def test_17_an_api_timeout_fails_closed() -> None:
    ev = world(POLICY, ci=gate.EvidenceError("timeout fetching workflow runs"))
    v = decide(ev=ev)
    assert v.state == "FAIL" and any("timeout" in r for r in v.reasons)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {},
        {"workflow_runs": "nope"},
        {"total_count": 1, "workflow_runs": [{"id": 1}]},
        {"total_count": 1, "workflow_runs": [run(1, "p") | {"id": "1"}]},
        {"total_count": 1, "workflow_runs": [run(1, "p") | {"created_at": "yesterday"}]},
        {"total_count": 1, "workflow_runs": [run(1, "p") | {"head_repository": "attacker/x"}]},  # not an object
        {"total_count": 1, "workflow_runs": [run(1, "p") | {"head_repository": {"full_name": 7}}]},
        {"total_count": 1, "workflow_runs": [run(1, "p") | {"head_branch": 5}]},
        {"total_count": 3, "workflow_runs": [run(1, "p")]},  # pagination: 2 runs missing
        {"workflow_runs": [run(1, "p")]},  # nothing says the page is complete
    ],
)
def test_17b_malformed_or_truncated_run_payloads_are_rejected(payload: Any) -> None:
    with pytest.raises(gate.EvidenceError):
        gate.parse_runs(payload)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"total_count": 1, "jobs": [{"conclusion": "success", "status": "completed"}]},  # no job identity
        {"total_count": 1, "jobs": [{"name": "", "conclusion": "success", "status": "completed"}]},
        {"total_count": 1, "jobs": [{"name": "x", "status": "completed"}]},
        {"total_count": 2, "jobs": [job("x")]},  # pagination
    ],
)
def test_17c_malformed_job_payloads_are_rejected(payload: Any) -> None:
    with pytest.raises(gate.EvidenceError):
        gate.parse_jobs(payload)


def test_17d_a_run_whose_jobs_were_never_fetched_fails() -> None:
    spec = spec_of("ci")
    r = run(2000, spec.workflow_path)
    ev = world(POLICY, ci=evidence([r], {}))
    v = decide(ev=ev)
    assert v.state == "FAIL" and any("jobs" in x for x in v.reasons)


# ============================ 18. duplicate / partial promotion ======================


@pytest.mark.parametrize("promotion", ["in_progress", "published", "partial"])
def test_18_a_concurrent_duplicate_or_partial_promotion_blocks(promotion: str) -> None:
    v = decide(request(promotion=promotion))
    assert v.state == "BLOCK"
    assert any(promotion.replace("_", " ") in r or "promotion" in r for r in v.reasons)


def test_18b_a_partial_release_asks_for_reconciliation_not_a_rollback() -> None:
    v = decide(request(promotion="partial"))
    assert any("reconcil" in r for r in v.reasons)
    assert not any("rollback" in r.lower() and "automatic" in r.lower() for r in v.reasons)


# ============================ staleness, informational, precedence ===================


def test_19_old_audit_evidence_on_the_same_sha_is_stale_not_proof() -> None:
    old = (NOW - timedelta(days=9)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ev = world(POLICY, **{"pip-audit": replace_run("pip-audit", created=old)})
    assert decide(ev=ev, waited=1).state == "PENDING"
    final = decide(ev=ev, waited=TIMEOUT)
    assert final.state == "FAIL" and any("stale" in r for r in final.reasons)


def test_19b_a_scheduled_audit_run_is_not_release_evidence_unless_listed_and_fresh() -> None:
    ev = world(POLICY, ci=replace_run("ci", event="schedule"))
    assert decide(ev=ev, waited=TIMEOUT).state == "FAIL"  # ci.yml has no schedule: ignored


def test_19c_dispatch_evidence_from_a_non_release_branch_is_ignored() -> None:
    ev = world(POLICY, ci=replace_run("ci", event="workflow_dispatch", branch="feature/x"))
    assert decide(ev=ev, waited=TIMEOUT).state == "FAIL"


@pytest.mark.parametrize(
    "branch",
    ["feature/x", "release/0.109", "master", "refs/heads/main", "dependabot/uv/x", "v0.108.0"],
)
def test_19d_push_evidence_from_a_branch_other_than_main_or_the_release_tag_is_not_evidence(
    branch: str,
) -> None:
    """Same SHA, canonical repo, right workflow, all green: still not release evidence."""
    ev = world(POLICY, ci=replace_run("ci", branch=branch))
    assert decide(ev=ev, waited=1).state == "PENDING"
    final = decide(ev=ev, waited=TIMEOUT)
    assert final.state == "FAIL"
    assert any(r.startswith("ci:") and "no eligible run" in r for r in final.reasons)


def test_19e_a_scheduled_run_on_another_branch_is_not_evidence_either() -> None:
    ev = world(
        POLICY, **{"pip-audit": replace_run("pip-audit", event="schedule", branch="feature/x")}
    )
    assert decide(ev=ev, waited=TIMEOUT).state == "FAIL"


def test_19f_the_same_push_run_on_main_counts_and_on_the_release_tag_does_not() -> None:
    """Evidence must exist before the tag, and a run on the tag starts after it."""
    assert decide(ev=world(POLICY, ci=replace_run("ci", branch="main"))).state == "PASS"
    v = decide(ev=world(POLICY, ci=replace_run("ci", branch=TAG)), waited=TIMEOUT)
    assert v.state == "FAIL" and any("no eligible run" in r for r in v.reasons)


def test_20_an_informational_failure_never_blocks_and_never_substitutes() -> None:
    info = next(s for s in POLICY if s.level == "informational")
    ev = world(POLICY, **{info.key: replace_run(info.key, conclusion="failure")})
    assert decide(ev=ev).state == "PASS"
    ev = world(POLICY)
    del ev["ci"]
    assert decide(ev=ev, waited=TIMEOUT).state == "FAIL"  # green informational cannot cover it


def test_21_severity_order_is_invalid_then_block_then_fail_then_pending() -> None:
    bad_ci = replace_run("ci", conclusion="failure")
    both = decide(request(promotion="partial"), world(POLICY, ci=bad_ci))
    assert both.state == "BLOCK"
    assert decide(request(repository="x/y"), world(POLICY, ci=bad_ci)).state == "INVALID"
    ev = world(POLICY, ci=bad_ci)
    del ev["npm-audit"]
    assert decide(ev=ev, waited=1).state == "FAIL"  # fail beats pending


def test_22_only_pass_authorizes() -> None:
    for state in ("FAIL", "PENDING", "INVALID", "BLOCK"):
        assert gate.ReleaseVerdict(state, ()).authorizes is False
    assert gate.ReleaseVerdict("PASS", ()).authorizes is True


def test_23_policy_digest_is_stable() -> None:
    d = gate.policy_digest(POLICY)
    assert d == gate.policy_digest(tuple(POLICY))
    assert len(d) == 64


#: One different value per CheckSpec field; the test below fails if a field is added unlisted.
_FIELD_CHANGES: dict[str, Any] = {
    "key": "ci-renamed",
    "workflow_path": ".github/workflows/other.yml",
    "level": "informational",
    "required_jobs": ("only-this",),
    "events": ("schedule",),
    "all_jobs_must_pass": False,
    "max_age_s": 5,
    "on_failure": "BLOCK",
    "implemented": False,
    "owner_issue": "owner-x",
    "push_on_main_only": True,
    "skipped_by_design": ("only-this",),
}


def test_23b_every_checkspec_field_has_a_digest_case() -> None:
    assert set(_FIELD_CHANGES) == {f.name for f in dataclasses.fields(gate.CheckSpec)}


@pytest.mark.parametrize("field", sorted(_FIELD_CHANGES))
def test_23c_the_digest_changes_with_every_field_of_every_check(field: str) -> None:
    base = gate.policy_digest(POLICY)
    for i, spec in enumerate(POLICY):
        changed = list(POLICY)
        changed[i] = dataclasses.replace(spec, **{field: _FIELD_CHANGES[field]})
        if changed[i] == spec:  # the value already equals the replacement: use a distinct one
            continue
        assert gate.policy_digest(tuple(changed)) != base, (field, spec.key)


def test_23d_dropping_or_reordering_a_check_changes_the_digest() -> None:
    base = gate.policy_digest(POLICY)
    assert gate.policy_digest(POLICY[1:]) != base
    assert gate.policy_digest(tuple(reversed(POLICY))) != base


def test_24_the_manifest_classifies_every_check_and_names_owning_issues() -> None:
    levels = {s.key: s.level for s in gate.RELEASE_POLICY_V1}
    for key in (
        "ci",
        "collector-ci",
        "pip-audit",
        "npm-audit",
        "license-policy",
        "metadata-store-security-gate",
    ):
        assert levels[key] == "mandatory"
    for key in ("golden-capsule", "oci-candidate-scan", "helm-candidate-smoke"):
        assert levels[key] == "mandatory"
        spec = spec_of(key, gate.RELEASE_POLICY_V1)
        assert spec.implemented and spec.owner_issue and spec.on_failure == "BLOCK"
    assert "build-integrity" not in levels  # nothing produces that evidence


# ============================ the full decision stays disconnected ===================


def test_25_the_existing_gate_surface_is_unchanged() -> None:
    for name in ("verdict", "wait_for_green", "main", "Verdict", "_github_fetch"):
        assert hasattr(gate, name)
    assert gate.verdict([], waited=0, grace=10).state == "wait"


DRY_RUN_WORKFLOW = "release-verdict-dry-run.yml"


def test_26_no_publishing_workflow_calls_the_full_verdict_or_the_dry_run() -> None:
    for wf in sorted((REPO / ".github" / "workflows").glob("*.yml")):
        text = wf.read_text()
        assert "decide_release" not in text, wf.name
        assert "RELEASE_POLICY" not in text, wf.name
        if wf.name != DRY_RUN_WORKFLOW:
            assert "--verdict-dry-run" not in text, wf.name


def test_26b_the_dry_run_workflow_cannot_publish_or_gate_anything() -> None:
    import yaml

    path = REPO / ".github" / "workflows" / DRY_RUN_WORKFLOW
    doc = yaml.safe_load(path.read_text())
    triggers = doc.get("on", doc.get(True))
    assert set(triggers) == {"workflow_dispatch"}  # not callable, not on a tag push
    assert doc["permissions"] == {"contents": "read"}
    for job in doc["jobs"].values():
        assert set(job["permissions"].values()) == {"read"}
        assert "github.ref == 'refs/heads/main'" in job["if"]  # main's evaluator only
        assert "secrets" not in str(job)
    # No publishing workflow waits on it, so its verdict cannot hold a release.
    for wf in sorted((REPO / ".github" / "workflows").glob("*.yml")):
        assert DRY_RUN_WORKFLOW not in wf.read_text() or wf.name == DRY_RUN_WORKFLOW


# ============================ the dry run (report only) ==============================

DRY_TAG = "v0.110.0"
DRY_SHA = "a41bc49b9bfffc47e1a8f8cc279e0eb41d01b8aa"
TAG_OBJECT = "1111111111111111111111111111111111111111"


def _pyproject(version: str) -> str:
    import base64

    return base64.b64encode(
        f'[project]\nname = "novafabric"\nversion = "{version}"\n'.encode()
    ).decode()


def _api(
    *,
    annotated: bool = True,
    compare: str = "ahead",
    version: str = "0.110.0",
    runs: dict[str, list[dict[str, Any]]] | None = None,
    jobs: dict[int, list[dict[str, Any]]] | None = None,
    broken: set[str] = frozenset(),  # type: ignore[assignment]
) -> tuple[Any, list[str]]:
    """A fake GitHub API answering the dry run's calls; records every path it serves."""
    seen: list[str] = []
    runs = runs or {}
    jobs = jobs or {}

    def fetch(path: str) -> dict[str, Any]:
        seen.append(path)
        for needle in broken:
            if needle in path:
                raise OSError(f"HTTP 502 for {needle}")
        if path.endswith(f"/git/ref/tags/{DRY_TAG}"):
            obj = (
                {"type": "tag", "sha": TAG_OBJECT}
                if annotated
                else {"type": "commit", "sha": DRY_SHA}
            )
            return {"object": obj}
        if path.endswith(f"/git/tags/{TAG_OBJECT}"):
            return {"object": {"type": "commit", "sha": DRY_SHA}}
        if "/compare/" in path:
            return {"status": compare}
        if "/contents/pyproject.toml" in path:
            return {"content": _pyproject(version)}
        if "/actions/workflows/" in path:
            wf = path.split("/actions/workflows/")[1].split("/")[0]
            items = runs.get(wf, [])
            return {"total_count": len(items), "workflow_runs": items}
        if "/actions/runs/" in path:
            rid = int(path.split("/actions/runs/")[1].split("/")[0])
            items = jobs.get(rid, [])
            return {"total_count": len(items), "jobs": items}
        raise AssertionError(f"unexpected API call {path}")

    return fetch, seen


def _green_api(**kw: Any) -> tuple[Any, list[str]]:
    """Every implemented check of the real manifest green on DRY_SHA, created at NOW."""
    runs: dict[str, list[dict[str, Any]]] = {}
    jobs: dict[int, list[dict[str, Any]]] = {}
    for i, spec in enumerate(gate.RELEASE_POLICY_V1):
        if not spec.implemented:
            continue
        wf = spec.workflow_path.rsplit("/", 1)[-1]
        if wf not in runs:  # checks that share a workflow share its run
            event = "push" if "push" in spec.events else "workflow_dispatch"
            runs[wf] = [
                run(
                    5000 + i,
                    spec.workflow_path,
                    sha=DRY_SHA,
                    event=event,
                    created=NOW.isoformat().replace("+00:00", "Z"),
                )
            ]
        listed = jobs.setdefault(runs[wf][0]["id"], [])
        have = {j["name"] for j in listed}
        listed.extend(job(n) for n in (spec.required_jobs or (spec.key,)) if n not in have)
    return _api(runs=runs, jobs=jobs, **kw)


def test_27_the_dry_run_peels_an_annotated_tag_and_reads_the_facts_from_the_api() -> None:
    fetch, _ = _api()
    req = gate.gather_request(fetch, CANON, DRY_TAG, gate.RELEASE_POLICY_V1)
    assert req.sha == req.tag_target_sha == DRY_SHA  # the commit, not the tag object
    assert req.ref == f"refs/tags/{DRY_TAG}"
    assert req.main_vs_sha == "ahead"
    assert req.package_version == "0.110.0"
    assert req.authorization is None  # never invented
    assert (
        req.policy_digest == req.trusted_policy_digest == gate.policy_digest(gate.RELEASE_POLICY_V1)
    )


def test_27b_a_lightweight_tag_needs_no_peeling() -> None:
    fetch, seen = _api(annotated=False)
    assert gate.gather_request(fetch, CANON, DRY_TAG, gate.RELEASE_POLICY_V1).sha == DRY_SHA
    assert not any("/git/tags/" in p for p in seen)


def test_27c_a_caller_commit_other_than_the_tag_is_reported_invalid() -> None:
    fetch, _ = _api()
    req = gate.gather_request(fetch, CANON, DRY_TAG, gate.RELEASE_POLICY_V1, sha=OTHER_SHA)
    verdict, lines = gate.dry_run_report(gate.RELEASE_POLICY_V1, req, {}, now=NOW)
    assert verdict.state == "INVALID"
    assert any("identity INVALID" in line and "tag resolves to" in line for line in lines)


def test_27d_a_version_that_does_not_match_the_tag_is_reported_invalid() -> None:
    fetch, _ = _api(version="0.111.0")
    req = gate.gather_request(fetch, CANON, DRY_TAG, gate.RELEASE_POLICY_V1)
    assert gate.dry_run_report(gate.RELEASE_POLICY_V1, req, {}, now=NOW)[0].state == "INVALID"


def test_27e_an_unreadable_api_answer_raises_rather_than_guessing() -> None:
    def fetch(path: str) -> dict[str, Any]:
        return {"object": {"type": "commit", "sha": "not-a-sha"}}

    with pytest.raises(gate.EvidenceError):
        gate.gather_request(fetch, CANON, DRY_TAG, gate.RELEASE_POLICY_V1)


def test_28_the_dry_run_never_fetches_an_unimplemented_check() -> None:
    ghost = gate.CheckSpec("ghost", ".github/workflows/ghost.yml", implemented=False)
    fetch, seen = _green_api()
    ev = gate.gather_evidence(fetch, CANON, DRY_SHA, (*gate.RELEASE_POLICY_V1, ghost))
    assert "ghost" not in ev
    assert not any("ghost.yml" in p for p in seen)


def test_28b_a_fetch_error_is_that_check_s_failure_never_a_pass() -> None:
    fetch, _ = _green_api(broken={"pip-audit.yml"})
    ev = gate.gather_evidence(fetch, CANON, DRY_SHA, gate.RELEASE_POLICY_V1)
    assert isinstance(ev["pip-audit"], gate.EvidenceError)
    assert isinstance(ev["ci"], gate.Evidence)
    req = gate.gather_request(fetch, CANON, DRY_TAG, gate.RELEASE_POLICY_V1)
    _, lines = gate.dry_run_report(gate.RELEASE_POLICY_V1, req, ev, now=NOW)
    assert any("FAIL" in line and "pip-audit: evidence unavailable" in line for line in lines)


def test_28c_jobs_are_fetched_only_for_runs_of_a_counted_event() -> None:
    spec = spec_of("ci", gate.RELEASE_POLICY_V1)
    pr_run = run(77, spec.workflow_path, sha=DRY_SHA, event="pull_request")
    fetch, seen = _api(runs={"ci.yml": [pr_run]})
    ev = gate.gather_evidence(fetch, CANON, DRY_SHA, gate.RELEASE_POLICY_V1)
    assert ev["ci"].jobs == {}  # type: ignore[union-attr]
    assert not any("/actions/runs/77/" in p for p in seen)


def test_29_with_every_check_green_the_real_manifest_still_blocks_without_authorization() -> None:
    fetch, _ = _green_api()
    req = gate.gather_request(fetch, CANON, DRY_TAG, gate.RELEASE_POLICY_V1)
    ev = gate.gather_evidence(fetch, CANON, req.sha, gate.RELEASE_POLICY_V1)
    verdict, lines = gate.dry_run_report(gate.RELEASE_POLICY_V1, req, ev, now=NOW)
    assert verdict.state == "BLOCK"  # no authorization
    assert any("no explicit owner authorization" in r for r in verdict.reasons)
    for spec in gate.RELEASE_POLICY_V1:
        assert any(" PASS " in line and f"{spec.key}:" in line for line in lines), spec.key
    assert lines[-1].startswith("verdict: BLOCK (dry run")


def test_29b_missing_evidence_is_reported_pending_as_a_gate_would_wait_for_it() -> None:
    fetch, _ = _api()
    req = gate.gather_request(fetch, CANON, DRY_TAG, gate.RELEASE_POLICY_V1)
    ev = gate.gather_evidence(fetch, CANON, req.sha, gate.RELEASE_POLICY_V1)
    _, lines = gate.dry_run_report(gate.RELEASE_POLICY_V1, req, ev, now=NOW)
    ci_line = next(line for line in lines if " ci: " in line)
    assert " PENDING " in ci_line and "no eligible run" in ci_line


def test_29c_a_run_still_in_progress_is_pending_not_failed() -> None:
    spec = spec_of("ci", gate.RELEASE_POLICY_V1)
    going = run(88, spec.workflow_path, sha=DRY_SHA, status="in_progress", conclusion=None)
    fetch, _ = _api(runs={"ci.yml": [going]}, jobs={88: [job("lint", None, "in_progress")]})
    req = gate.gather_request(fetch, CANON, DRY_TAG, gate.RELEASE_POLICY_V1)
    ev = gate.gather_evidence(fetch, CANON, req.sha, gate.RELEASE_POLICY_V1)
    _, lines = gate.dry_run_report(gate.RELEASE_POLICY_V1, req, ev, now=NOW)
    ci_line = next(line for line in lines if " ci: " in line)
    assert " PENDING " in ci_line and "in_progress" in ci_line


@pytest.mark.parametrize("field", ["head_branch", "head_repository"])
def test_29d_a_run_missing_an_identity_field_is_an_evidence_error(field: str) -> None:
    spec = spec_of("ci", gate.RELEASE_POLICY_V1)
    bad = run(89, spec.workflow_path, sha=DRY_SHA)
    del bad[field]
    fetch, _ = _api(runs={"ci.yml": [bad]})
    ev = gate.gather_evidence(fetch, CANON, DRY_SHA, gate.RELEASE_POLICY_V1)
    assert isinstance(ev["ci"], gate.EvidenceError)
    assert field in str(ev["ci"])


@pytest.mark.parametrize("tag", ["", "0.110.0", "v0.110", "main", "v0.110.0-rc1", "v0.110.0\n"])
def test_30_the_dry_run_refuses_anything_but_a_release_tag(tag: str) -> None:
    fetch, seen = _api()
    with pytest.raises(gate.EvidenceError):
        gate.verdict_dry_run(fetch, CANON, tag)
    assert seen == []


def test_30b_the_cli_reports_and_exits_0_whatever_the_verdict(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fetch, _ = _api()
    monkeypatch.setattr(gate, "_github_fetch", lambda token: fetch)
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    rc = gate.main(["--repo", CANON, "--sha", OTHER_SHA, "--verdict-dry-run", DRY_TAG])
    out = capsys.readouterr().out
    assert rc == 0
    assert out.splitlines()[-1].startswith("verdict: BLOCK")
    assert f"at {DRY_SHA}" in out  # the tag's commit, not the caller's --sha
    assert "verdict: BLOCK" in summary.read_text()


def test_30d_an_empty_tag_is_refused_not_mistaken_for_the_production_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fetch, seen = _api()
    monkeypatch.setattr(gate, "_github_fetch", lambda token: fetch)
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setattr(gate, "wait_for_green", lambda *a, **k: pytest.fail("production path ran"))
    assert gate.main(["--repo", CANON, "--sha", OTHER_SHA, "--verdict-dry-run", ""]) == 2
    assert seen == []
    assert "not a release tag" in capsys.readouterr().err


def test_30e_a_truncated_http_answer_exits_2_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import http.client

    def fetch(path: str) -> dict[str, Any]:
        raise http.client.IncompleteRead(b"{")

    monkeypatch.setattr(gate, "_github_fetch", lambda token: fetch)
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    assert gate.main(["--repo", CANON, "--verdict-dry-run", DRY_TAG]) == 2
    assert "IncompleteRead" in capsys.readouterr().err


def test_30f_an_unwritable_job_summary_still_reports_and_exits_0(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fetch, _ = _api()
    monkeypatch.setattr(gate, "_github_fetch", lambda token: fetch)
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "missing-dir" / "summary.md"))
    assert gate.main(["--repo", CANON, "--verdict-dry-run", DRY_TAG]) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines()[-1].startswith("verdict: BLOCK")
    assert "job summary not written" in captured.err


def test_30c_the_cli_exits_2_when_the_facts_cannot_be_gathered(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fetch, _ = _api(broken={"/git/ref/tags/"})
    monkeypatch.setattr(gate, "_github_fetch", lambda token: fetch)
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    assert gate.main(["--repo", CANON, "--verdict-dry-run", DRY_TAG]) == 2
    assert "could not gather facts" in capsys.readouterr().err


# ============================ manifest vs the real workflow files ====================


def _job_names(workflow_path: str) -> set[str]:
    """Display names GitHub gives the jobs of a workflow, expanding single-axis matrices."""
    import yaml

    doc = yaml.safe_load((REPO / workflow_path).read_text())
    names: set[str] = set()
    for key, spec in doc["jobs"].items():
        template = str(spec.get("name", key))
        matrix = (spec.get("strategy") or {}).get("matrix") or {}
        axes = {k: v for k, v in matrix.items() if isinstance(v, list)}
        if not axes:
            names.add(template)
            continue
        (axis, values), *_ = axes.items()
        for value in values:
            names.add(
                template.replace(f"${{{{ matrix.{axis} }}}}", str(value)).replace(
                    "${{ strategy.job-total }}", str(len(values))
                )
            )
    return names


@pytest.mark.parametrize(
    "spec", [s for s in gate.RELEASE_POLICY_V1 if s.implemented], ids=lambda s: s.key
)
def test_27_every_required_job_of_an_implemented_check_exists_in_its_workflow(spec: Any) -> None:
    """If a workflow renames or drops a job the manifest names, this fails instead of the gate."""
    assert (REPO / spec.workflow_path).is_file(), spec.workflow_path
    missing = set(spec.required_jobs) - _job_names(spec.workflow_path)
    assert not missing, f"{spec.key}: {sorted(missing)} not produced by {spec.workflow_path}"


# ============================ round 3: availability, ordering, messages ==============


def _ci_two_runs(*extra: dict[str, Any], main_id: int = 2000) -> Any:
    """Evidence for ``ci``: one valid push-on-main run plus *extra* runs that have no jobs."""
    spec = spec_of("ci")
    good = run(main_id, spec.workflow_path)
    jobs = {main_id: [job(n) for n in spec.required_jobs]}
    return evidence([good, *extra], jobs)


def _fork_pr_run(rid: int = 2001, **over: Any) -> dict[str, Any]:
    return run(
        rid,
        spec_of("ci").workflow_path,
        event="pull_request",
        branch="feature",
        repo="attacker/novafabric",
        **over,
    )


def test_28_a_same_sha_fork_pull_request_run_cannot_invalidate_a_green_check() -> None:
    """Griefing: anyone can open a PR whose head is the release SHA. It is not evidence."""
    v = decide(ev=world(POLICY, ci=_ci_two_runs(_fork_pr_run())))
    assert v.state == "PASS", v.reasons


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_28b_a_fork_run_with_an_eligible_event_still_invalidates(event: str) -> None:
    fork = run(2001, spec_of("ci").workflow_path, event=event, repo="attacker/novafabric")
    assert decide(ev=world(POLICY, ci=_ci_two_runs(fork))).state == "INVALID"


def test_28c_a_pull_request_run_on_another_sha_or_workflow_is_ignored_not_invalid() -> None:
    other_sha = run(2001, spec_of("ci").workflow_path, event="pull_request", sha=OTHER_SHA)
    other_path = run(2002, ".github/workflows/evil.yml", event="pull_request")
    v = decide(ev=world(POLICY, ci=_ci_two_runs(other_sha, other_path)))
    assert v.state == "PASS", v.reasons


def test_28d_a_deleted_fork_run_with_null_head_repository_is_ignored_when_ineligible() -> None:
    ghost = _fork_pr_run() | {"head_repository": None}
    runs = gate.parse_runs({"total_count": 1, "workflow_runs": [ghost]})  # must not raise
    assert runs[0]["head_repository"] is None
    assert decide(ev=world(POLICY, ci=_ci_two_runs(ghost))).state == "PASS"


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_28e_a_null_head_repository_on_an_eligible_event_run_fails_closed(event: str) -> None:
    ghost = run(2001, spec_of("ci").workflow_path, event=event) | {"head_repository": None}
    v = decide(ev=world(POLICY, ci=_ci_two_runs(ghost)))
    assert v.state == "INVALID" and any("head repository" in r for r in v.reasons)


def test_28f_a_null_head_branch_never_crashes_and_is_never_release_evidence() -> None:
    headless_pr = _fork_pr_run() | {"head_branch": None}
    assert decide(ev=world(POLICY, ci=_ci_two_runs(headless_pr))).state == "PASS"
    only = run(2000, spec_of("ci").workflow_path) | {"head_branch": None}
    ev = world(POLICY, ci=evidence([only], {2000: [job(n) for n in spec_of("ci").required_jobs]}))
    assert decide(ev=ev, waited=TIMEOUT).state == "FAIL"  # nothing eligible remains


def test_28g_other_malformed_fields_are_still_rejected() -> None:
    for bad in ({"id": None}, {"event": None}, {"path": None}, {"head_sha": None}):
        with pytest.raises(gate.EvidenceError):
            gate.parse_runs({"total_count": 1, "workflow_runs": [run(1, "p") | bad]})


def test_29_the_higher_run_id_breaks_a_created_at_tie_in_either_list_order() -> None:
    spec = spec_of("ci")
    names = list(spec.required_jobs)
    same = "2026-11-22T16:30:00Z"
    low_ok = run(1, spec.workflow_path, created=same)
    high_bad = run(2, spec.workflow_path, created=same, conclusion="failure")
    jobs = {1: [job(n) for n in names], 2: [job(n) for n in names]}
    assert decide(ev=world(POLICY, ci=evidence([low_ok, high_bad], jobs))).state == "FAIL"
    assert decide(ev=world(POLICY, ci=evidence([high_bad, low_ok], jobs))).state == "FAIL"
    low_bad = run(1, spec.workflow_path, created=same, conclusion="failure")
    high_ok = run(2, spec.workflow_path, created=same)
    assert decide(ev=world(POLICY, ci=evidence([low_bad, high_ok], jobs))).state == "PASS"


def test_29b_a_timezone_naive_created_at_is_rejected() -> None:
    naive = run(1, "p") | {"created_at": "2026-11-22T16:28:52"}
    with pytest.raises(gate.EvidenceError, match="timezone"):
        gate.parse_runs({"total_count": 1, "workflow_runs": [naive]})


def test_21b_invalid_evidence_outranks_a_missing_authorization() -> None:
    """INVALID (from evidence) and BLOCK (from authorization) together: INVALID wins."""
    ev = world(POLICY, ci=replace_run("ci", sha=OTHER_SHA))
    v = decide(request(authorization=None), ev)
    assert v.state == "INVALID"


def test_30_a_missing_audit_run_says_exactly_how_to_satisfy_it() -> None:
    ev = world(POLICY)
    del ev["npm-audit"]
    reason = decide(ev=ev, waited=1).reasons[0]
    assert reason == (
        "npm-audit: no eligible run for 9b7b31b9d54a; to satisfy it, before the tag is pushed: "
        "`gh workflow run npm-audit.yml --ref main` while 9b7b31b9d54a is its head or a "
        "push/schedule run of .github/workflows/npm-audit.yml on main on exactly this SHA; "
        "evidence must be at most 24h old"
    )


def test_30b_stale_evidence_gets_the_same_instruction() -> None:
    old = (NOW - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ev = world(POLICY, **{"pip-audit": replace_run("pip-audit", created=old)})
    reason = decide(ev=ev, waited=1).reasons[0]
    assert reason.startswith(
        "pip-audit: only stale evidence for 9b7b31b9d54a; to satisfy it, before the tag "
    )
    assert reason.endswith("evidence must be at most 24h old")


def test_30c_a_check_that_cannot_be_dispatched_is_not_told_to_dispatch() -> None:
    policy = tuple(
        dataclasses.replace(s, events=("push",), max_age_s=None) if s.key == "collector-ci" else s
        for s in POLICY
    )
    ev = world(policy)
    del ev["collector-ci"]
    reason = decide(ev=ev, policy=policy, waited=1).reasons[0]
    assert "gh workflow run" not in reason
    assert (
        "a push run of .github/workflows/collector-ci.yml on main on exactly this SHA" in reason
    )
    assert "old" not in reason  # no age bound on this one


def test_11g_an_annotated_tags_own_object_id_is_not_the_release_commit() -> None:
    """The v0.109.0 tag is annotated: its object id (01f2d02e...) differs from the commit."""
    tag_object = "01f2d02edd365d9da02e248d290e6ff7a3debc02"
    v = decide(request(tag_target_sha=tag_object))
    assert v.state == "INVALID"
    assert any("peeled commit" in r for r in v.reasons)
