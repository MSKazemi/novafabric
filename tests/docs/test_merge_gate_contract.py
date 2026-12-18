"""What the ``main`` merge gate relies on, and what the docs may claim about it (#216).

``main`` requires one status check, ``ci-ok``. GitHub counts a job skipped by its ``if:`` as
successful, and leaves the checks of a workflow skipped by a path filter pending, which blocks
the merge (GitHub docs, "Troubleshooting required status checks"). So the gate holds only while:

- the check keeps its name and no other job can report the same name;
- ``ci.yml`` starts on every pull request to ``main`` (a missing check blocks the merge);
- no ``ci.yml`` job can be skipped, or hide a failure, on a pull request;
- the jobs report on dependency-update pull requests, which get no secrets and a read-only token.

``test_ci_ok_and_scheduled_alerts.py`` covers the aggregate's own logic (``needs:``,
``always()``, the result script). This file covers its surroundings.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from _public_tree import tracked_paths

from docs._workflow_files import public_workflow_paths

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"
GUARD = "github.repository == 'MSKazemi/novafabric'"

#: The only job conditions that cannot skip a job on a pull request in the public repository.
#: ``coverage`` and ``ci-ok`` also run after a failed dependency.
ALLOWED_CI_CONDITIONS = frozenset({GUARD, f"(!cancelled()) && {GUARD}", f"always() && {GUARD}"})

#: Jobs that only sum up other jobs of their workflow. The release manifest names the jobs
#: that produce evidence; the verdict requires every job of a run to succeed anyway.
AGGREGATE_JOBS = frozenset({"npm-audit-ok"})

#: Workflows whose job results the merge gate or a proposal to extend it depends on.
GATE_WORKFLOWS = ("ci.yml", "pip-audit.yml", "license-policy.yml", "npm-audit.yml")


def _load(path: Path) -> dict[Any, Any]:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(doc, dict), path
    return doc


def _on(doc: dict[Any, Any]) -> dict[str, Any]:
    on = doc.get("on", doc.get(True))  # PyYAML reads the bare key `on` as True
    assert isinstance(on, dict), on
    return on


def _check_names(job_id: str, job: dict[str, Any]) -> list[str]:
    """The check names a job reports: its ``name:`` (or id), once per matrix value."""
    name = str(job.get("name") or job_id)
    matrix = (job.get("strategy") or {}).get("matrix") or {}
    names = [name]
    for key, values in matrix.items():
        if isinstance(values, list):
            token = "${{ matrix." + str(key) + " }}"
            names = [n.replace(token, str(v)) for n in names for v in values]
    return names


def _pull_request_gaps(doc: dict[Any, Any]) -> list[str]:
    """Why a pull request to ``main`` could start no run of this workflow."""
    on = _on(doc)
    if "pull_request" not in on:
        return ["no pull_request trigger"]
    trigger = on["pull_request"] or {}
    gaps = [key for key in ("paths", "paths-ignore", "branches-ignore", "types") if key in trigger]
    if "branches" in trigger and "main" not in trigger["branches"]:
        gaps.append("branches without main")
    return gaps


def _skip_or_mask_problems(jobs: dict[str, Any]) -> list[str]:
    """Jobs that could be skipped on a pull request, or fail while reporting success."""
    problems = []
    for job_id, job in jobs.items():
        condition = " ".join(str(job.get("if", "")).split())
        if condition and condition not in ALLOWED_CI_CONDITIONS:
            problems.append(f"{job_id}: condition {condition!r}")
        if job.get("continue-on-error"):
            problems.append(f"{job_id}: continue-on-error")
        for step in job.get("steps") or []:
            if step.get("continue-on-error"):
                problems.append(f"{job_id}: step continue-on-error")
    return problems


# ---------------------------------------------------------------------------
# The required check's name
# ---------------------------------------------------------------------------


def test_ci_ok_reports_under_exactly_that_name() -> None:
    job = _load(WORKFLOWS / "ci.yml")["jobs"]["ci-ok"]
    assert job.get("name", "ci-ok") == "ci-ok", "the ruleset requires the context `ci-ok`"
    assert "strategy" not in job, "a matrix would rename the context to `ci-ok (…)`"


def test_no_other_job_can_report_ci_ok() -> None:
    reporters = [
        f"{path.name}:{job_id}"
        for path in public_workflow_paths(REPO)
        for job_id, job in _load(path)["jobs"].items()
        if "ci-ok" in _check_names(job_id, job)
    ]
    assert reporters == ["ci.yml:ci-ok"], (
        "a second job named ci-ok would satisfy the required check in the place of the real one"
    )


def test_check_names_see_a_renamed_or_matrixed_job() -> None:
    assert _check_names("gate", {"name": "ci-ok"}) == ["ci-ok"]
    matrixed = {"name": "audit (${{ matrix.tree }})", "strategy": {"matrix": {"tree": ["a", "b"]}}}
    assert _check_names("audit", matrixed) == ["audit (a)", "audit (b)"]


def test_the_release_manifest_names_jobs_the_audit_workflows_report() -> None:
    """#219's report-only verdict finds audit evidence by workflow file and job name."""
    scripts = str(REPO / "scripts")
    sys.path.insert(0, scripts)
    try:
        import require_green_ci as gate
    finally:
        sys.path.remove(scripts)
    checked = []
    for spec in gate.RELEASE_POLICY_V1:
        if spec.key not in ("pip-audit", "npm-audit", "license-policy"):
            continue
        jobs = _load(REPO / spec.workflow_path)["jobs"]
        reported = {
            name
            for job_id, job in jobs.items()
            if job_id not in AGGREGATE_JOBS
            for name in _check_names(job_id, job)
        }
        # Equality, not containment: a job the manifest does not name is a job whose absence
        # nobody notices. npm-audit named three of its four trees until 2026-12 (#219).
        assert set(spec.required_jobs) == reported, f"{spec.key}: {reported}"
        checked.append(spec.key)
    assert sorted(checked) == ["license-policy", "npm-audit", "pip-audit"]


# ---------------------------------------------------------------------------
# Missing and unexpectedly skipped checks
# ---------------------------------------------------------------------------


def test_ci_starts_on_every_pull_request_to_main() -> None:
    assert _pull_request_gaps(_load(WORKFLOWS / "ci.yml")) == []


@pytest.mark.parametrize(
    ("trigger", "gap"),
    [
        ({"push": {}}, "no pull_request trigger"),
        ({"pull_request": {"paths": ["src/**"]}}, "paths"),
        ({"pull_request": {"paths-ignore": ["docs/**"]}}, "paths-ignore"),
        ({"pull_request": {"types": ["opened"]}}, "types"),
        ({"pull_request": {"branches": ["release"]}}, "branches without main"),
    ],
)
def test_a_trigger_that_can_leave_the_check_missing_is_caught(
    trigger: dict[str, Any], gap: str
) -> None:
    assert gap in _pull_request_gaps({"on": trigger})


def test_no_ci_job_can_be_skipped_or_hide_a_failure() -> None:
    jobs = _load(WORKFLOWS / "ci.yml")["jobs"]
    assert len(jobs) >= 11  # not vacuous
    assert _skip_or_mask_problems(jobs) == [], (
        "ci-ok passes a skipped job, so a mandatory job must have no condition that can skip it. "
        "A check that applies only to some changes needs an RFC before it joins ci.yml."
    )


@pytest.mark.parametrize(
    "job",
    [
        {"if": f"github.event_name == 'push' && {GUARD}"},
        {"if": f"github.actor != 'dependabot[bot]' && {GUARD}"},
        {"if": f"{GUARD} && needs.changes.outputs.src == 'true'"},
        {"if": GUARD, "continue-on-error": True},
        {"if": GUARD, "steps": [{"run": "pytest", "continue-on-error": True}]},
    ],
)
def test_a_job_that_could_pass_without_running_is_caught(job: dict[str, Any]) -> None:
    assert _skip_or_mask_problems({"mandatory": job})


@pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("jq") is None, reason="needs bash and jq"
)
def test_every_real_ci_job_can_turn_ci_ok_red() -> None:
    """The aggregate's script, fed the real ``needs:`` list of ``ci.yml``."""
    ci_ok = _load(WORKFLOWS / "ci.yml")["jobs"]["ci-ok"]
    needs = ci_ok["needs"]

    def verdict(**overrides: str) -> int:
        results = {job: {"result": overrides.get(job, "success")} for job in needs}
        return subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", ci_ok["steps"][0]["run"]],
            env={"PATH": os.environ["PATH"], "RESULTS": json.dumps(results)},
            capture_output=True,
            check=False,
            timeout=30,
        ).returncode

    assert verdict() == 0
    for job in needs:
        assert verdict(**{job: "failure"}) != 0, job
    # A failed shard skips the job that depends on it: the failure still decides.
    assert verdict(unit="failure", coverage="skipped") != 0


# ---------------------------------------------------------------------------
# Gates that `ci-ok` carries through the unit suite
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("test_file", "test_name"),
    [
        (
            "tests/packaging_metadata/test_license_policy.py",
            "test_installed_tree_satisfies_the_license_policy",
        ),
        ("tests/docs/test_doc_links.py", "test_no_broken_relative_links_in_public_docs"),
    ],
)
def test_the_unit_suite_runs_the_gate(test_file: str, test_name: str) -> None:
    """The docs say a licence violation or a broken link blocks a merge: these tests do it."""
    source = (REPO / test_file).read_text(encoding="utf-8")
    assert re.search(rf"^def {test_name}\(", source, re.MULTILINE), test_name
    assert not re.search(rf"@pytest\.mark\.(skip|xfail|container)[^\n]*\ndef {test_name}\b", source)


def test_the_unit_job_scans_the_environment_the_license_job_scans() -> None:
    def environment(workflow: str, job_id: str) -> tuple[list[str], list[str]]:
        steps = _load(WORKFLOWS / workflow)["jobs"][job_id]["steps"]
        syncs = [s["run"].strip() for s in steps if str(s.get("run", "")).startswith("uv sync")]
        pythons = [
            s["with"]["python-version"] for s in steps if "python-version" in s.get("with", {})
        ]
        return syncs, pythons

    unit = environment("ci.yml", "unit")
    assert unit == (["uv sync --frozen --all-extras"], ["3.12"])
    assert environment("license-policy.yml", "license-policy") == unit


# ---------------------------------------------------------------------------
# Dependency-update pull requests, and the private mirror
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("workflow", GATE_WORKFLOWS)
def test_gate_workflows_report_on_a_dependency_update(workflow: str) -> None:
    """A Dependabot run has no repository secrets and a read-only token."""
    text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
    doc = _load(WORKFLOWS / workflow)
    assert not re.search(r"secrets\.(?!GITHUB_TOKEN\b)\w+", text)
    permissions = [doc.get("permissions")] + [j.get("permissions") for j in doc["jobs"].values()]
    for granted in filter(None, permissions):
        assert set(granted.values()) <= {"read", "none"}, granted
    conditions = " ".join(str(job.get("if", "")) for job in doc["jobs"].values())
    assert "github.actor" not in conditions and "dependabot" not in conditions


@pytest.mark.parametrize("workflow", GATE_WORKFLOWS)
def test_gate_workflows_run_nothing_outside_the_public_repository(workflow: str) -> None:
    for job_id, job in _load(WORKFLOWS / workflow)["jobs"].items():
        assert GUARD in str(job.get("if", "")), f"{workflow}:{job_id}"


# ---------------------------------------------------------------------------
# What the documents claim
# ---------------------------------------------------------------------------


def _read(rel: str) -> str:
    return " ".join((REPO / rel).read_text(encoding="utf-8").split())


@pytest.mark.parametrize("rel", ["SECURITY.md", "CONTRIBUTING.md", "docs/ci.md"])
def test_the_document_names_ci_ok_and_says_the_audits_are_not_required(rel: str) -> None:
    text = _read(rel)
    assert "`ci-ok`" in text
    assert "not required checks" in text, rel


def test_security_does_not_claim_the_audits_block_a_merge() -> None:
    text = _read("SECURITY.md")
    assert "findings block merges" not in text
    assert "no required-status-check rule" not in text


def test_the_ci_doc_defines_every_check_state() -> None:
    text = (REPO / "docs" / "ci.md").read_text(encoding="utf-8")
    section = text.split("## Check states at the merge gate", 1)[-1].split("\n## ", 1)[0]
    rows = [line.split("|")[1].strip() for line in section.splitlines() if line.startswith("|")]
    for state in ("Applicable", "Not applicable", "Failed", "Missing", "Unexpectedly skipped"):
        assert state in rows, f"no row for {state!r}: {rows}"


def test_the_ci_doc_lists_every_path_filtered_pull_request_workflow() -> None:
    filtered = set()
    for path in public_workflow_paths(REPO):
        trigger = _on(_load(path)).get("pull_request")
        if isinstance(trigger, dict) and ("paths" in trigger or "paths-ignore" in trigger):
            filtered.add(path.name)
    text = (REPO / "docs" / "ci.md").read_text(encoding="utf-8")
    finding = text.split("**Path-filtered workflows cannot simply be made required checks.**", 1)[1]
    finding = finding.split("\n7. ", 1)[0]
    assert set(re.findall(r"`([\w-]+\.yml)`", finding)) == filtered


def test_security_names_every_npm_lockfile_the_audit_covers() -> None:
    """SECURITY.md says ``npm audit`` covers every tracked lockfile; the list must be that set."""
    tracked = set(tracked_paths(REPO, "*package-lock.json"))
    workflow = _load(WORKFLOWS / "npm-audit.yml")
    trees = workflow["jobs"]["audit"]["strategy"]["matrix"]["tree"]
    audited = {f"{tree}/package-lock.json" for tree in trees}
    assert audited == tracked, f"tracked but not audited: {sorted(tracked - audited)}"
    pushed = set(_on(workflow)["push"]["paths"])
    assert tracked <= pushed, f"a push changing these starts no audit: {sorted(tracked - pushed)}"
    bullet = (
        _read("SECURITY.md")
        .split("CI runs `npm audit` against every tracked", 1)[1]
        .split("behind the same severity gate", 1)[0]
    )
    named = {f"{d}package-lock.json" for d in re.findall(r"`([\w./-]+/)`", bullet)}
    assert named == tracked, f"SECURITY.md names {sorted(named)}, tracked {sorted(tracked)}"


def test_the_ci_doc_does_not_call_the_run_alerts_unexercised() -> None:
    """#509 was opened by ``scheduled-run-alerts.yml``; the doc must not say it never ran."""
    text = (REPO / "docs" / "ci.md").read_text(encoding="utf-8")
    assert "no scheduled run has exercised it yet" not in text
    assert "until a scheduled failure has exercised it" not in text
