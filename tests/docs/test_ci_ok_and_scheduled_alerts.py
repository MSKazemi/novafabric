"""The ``ci-ok`` aggregate check and the scheduled-run alert workflow (#217, #441).

``ci-ok`` (in ``ci.yml``) is the one status check a maintainer makes required, so it must
need every other ``ci.yml`` job, run even when one of them failed, and fail unless each
concluded ``success`` or ``skipped``. ``scheduled-run-alerts.yml`` turns a failed scheduled
run into an issue and closes it on the next green scheduled run; it must watch exactly the
scheduled workflows (minus OpenSSF Scorecard), act only on ``schedule`` runs, and hold
write access on its one job only.

The two shell scripts are executed here, ``gh`` replaced by a stub that records its
arguments, so the decision logic is tested and not only the YAML shape.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from docs._workflow_files import public_workflow_paths

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"
CI = WORKFLOWS / "ci.yml"
ALERTS = WORKFLOWS / "scheduled-run-alerts.yml"
PUBLIC_REPO_GUARD = "github.repository == 'MSKazemi/novafabric'"

#: Scheduled, but deliberately not watched: an informational report whose action image
#: outages turn it red without meaning anything about this code (docs/ci.md, Findings).
UNWATCHED_SCHEDULED = frozenset({"OpenSSF Scorecard"})

_HAVE_SHELL = shutil.which("bash") is not None and shutil.which("jq") is not None
needs_shell = pytest.mark.skipif(not _HAVE_SHELL, reason="needs bash and jq on PATH")


def _load(path: Path) -> dict[Any, Any]:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(doc, dict)
    return doc


def _on(doc: dict[Any, Any]) -> Any:
    return doc.get("on", doc.get(True))  # PyYAML reads the bare key `on` as True


def _needs(job: dict[str, Any]) -> list[str]:
    needs = job.get("needs") or []
    return [needs] if isinstance(needs, str) else list(needs)


def _uses(job: dict[str, Any]) -> list[str]:
    return [str(step.get("uses")) for step in job.get("steps") or [] if step.get("uses")]


def _scheduled_workflow_names() -> set[str]:
    names = set()
    for path in public_workflow_paths(REPO):
        doc = _load(path)
        on = _on(doc)
        if isinstance(on, dict) and "schedule" in on:
            names.add(str(doc["name"]))
    return names


# ---------------------------------------------------------------------------
# ci-ok: structure
# ---------------------------------------------------------------------------


def _ci_ok() -> dict[str, Any]:
    jobs = _load(CI)["jobs"]
    assert "ci-ok" in jobs, "ci.yml lost its ci-ok aggregate job"
    return jobs["ci-ok"]


def test_ci_ok_needs_every_other_ci_job() -> None:
    jobs = set(_load(CI)["jobs"])
    needs = _needs(_ci_ok())
    assert len(needs) == len(set(needs)), f"duplicate needs: {needs}"
    assert set(needs) == jobs - {"ci-ok"}, (
        "ci-ok must need every other ci.yml job, or a red job would not fail the required "
        f"check. Missing: {sorted(jobs - {'ci-ok'} - set(needs))}; "
        f"unknown: {sorted(set(needs) - jobs)}"
    )
    assert len(needs) >= 10, needs  # not vacuous


def test_ci_ok_runs_even_when_a_needed_job_failed() -> None:
    cond = str(_ci_ok().get("if", ""))
    assert "always()" in cond, (
        "without always() a failed dependency skips ci-ok, and a skipped required check passes"
    )
    assert PUBLIC_REPO_GUARD in cond


def test_ci_ok_checks_nothing_out_and_reads_results_through_env() -> None:
    job = _ci_ok()
    assert _uses(job) == [], f"ci-ok runs no action and no checkout: {_uses(job)}"
    (step,) = job["steps"]
    assert step["env"]["RESULTS"] == "${{ toJSON(needs) }}"
    assert "${{" not in step["run"]


# ---------------------------------------------------------------------------
# ci-ok: checks that a committed generated file still matches its source (#645)
# ---------------------------------------------------------------------------

#: The ci.yml job that runs each such check. A job listed here must exist and be needed by
#: ci-ok; a check run from another workflow cannot block a merge.
GENERATED_ARTIFACT_JOBS = {
    "lint": "uv lock --check",  # uv.lock from pyproject.toml
    "sdk-ts": "npm run check:drift",  # the SDK's types.gen.ts from api/openapi.yaml
}

#: A step that runs one of these compares a committed generated file with its source.
_DRIFT_COMMAND = re.compile(r"npm run check:drift|uv lock --check|gen_\w+\.py --check")

#: Such steps outside ci.yml that need not block, each with the reason.
NOT_BLOCKING = {
    # Its source tree is not in the public repository, where ci-ok runs: a no-op there.
    ("docs.yml", "gen_decisions_index.py --check"),
}


def _drift_steps() -> list[tuple[str, str, str]]:
    found = []
    for path in public_workflow_paths(REPO):
        for job_id, job in _load(path)["jobs"].items():
            for step in job.get("steps") or []:
                for match in _DRIFT_COMMAND.finditer(str(step.get("run", ""))):
                    found.append((path.name, job_id, match.group(0)))
    return found


def test_ci_ok_needs_every_generated_artifact_job() -> None:
    steps = _drift_steps()
    needs = set(_needs(_ci_ok()))
    for job_id, command in GENERATED_ARTIFACT_JOBS.items():
        assert ("ci.yml", job_id, command) in steps, f"ci.yml job {job_id} must run {command!r}"
        assert job_id in needs, f"ci-ok does not need {job_id}, so {command!r} cannot block"


def test_no_generated_artifact_check_runs_where_it_cannot_block() -> None:
    needs = set(_needs(_ci_ok()))
    loose = [
        f"{workflow}:{job_id}: {command}"
        for workflow, job_id, command in _drift_steps()
        if not (workflow == "ci.yml" and job_id in needs)
        and not any(w == workflow and c.endswith(command) for w, c in NOT_BLOCKING)
    ]
    assert loose == [], f"move these into ci.yml, under ci-ok: {loose}"


# ---------------------------------------------------------------------------
# ci-ok: the result check, executed
# ---------------------------------------------------------------------------


def _run_ci_ok(results: dict[str, str]) -> subprocess.CompletedProcess[str]:
    script = _ci_ok()["steps"][0]["run"]
    payload = json.dumps({job: {"result": r, "outputs": {}} for job, r in results.items()})
    return subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", script],
        env={"PATH": os.environ["PATH"], "RESULTS": payload},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


@needs_shell
@pytest.mark.parametrize(
    "results",
    [
        {"lint": "success", "unit": "success"},
        {"lint": "success", "unit": "skipped"},
        {"lint": "skipped"},
    ],
)
def test_ci_ok_passes_when_every_job_succeeded_or_was_skipped(results: dict[str, str]) -> None:
    proc = _run_ci_ok(results)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@needs_shell
@pytest.mark.parametrize("bad", ["failure", "cancelled", "", "weird"])
def test_ci_ok_fails_on_any_other_result_and_names_the_job(bad: str) -> None:
    proc = _run_ci_ok({"lint": "success", "integration": bad, "web": "skipped"})
    assert proc.returncode != 0
    assert "integration" in proc.stdout
    assert "lint (" not in proc.stdout.split("not green:", 1)[-1]


@needs_shell
def test_ci_ok_fails_closed_on_no_results() -> None:
    proc = _run_ci_ok({})
    assert proc.returncode != 0
    assert "no job results" in proc.stdout


# ---------------------------------------------------------------------------
# scheduled-run-alerts.yml: structure
# ---------------------------------------------------------------------------


def _alerts() -> dict[Any, Any]:
    return _load(ALERTS)


def _alert_job() -> dict[str, Any]:
    (job,) = _alerts()["jobs"].values()
    return job


def test_the_watched_list_is_every_scheduled_workflow_except_scorecard() -> None:
    on = _on(_alerts())
    assert set(on) == {"workflow_run"}, on
    watched = on["workflow_run"]["workflows"]
    scheduled = _scheduled_workflow_names()
    assert UNWATCHED_SCHEDULED <= scheduled, "Scorecard is no longer scheduled; update this test"
    assert len(watched) == len(set(watched)), watched
    assert set(watched) == scheduled - UNWATCHED_SCHEDULED, (
        "workflow_run matches workflows by their `name:`. "
        f"Not watched: {sorted(scheduled - UNWATCHED_SCHEDULED - set(watched))}; "
        f"not a scheduled workflow name: {sorted(set(watched) - scheduled)}"
    )
    assert len(watched) >= 6, watched  # not vacuous
    assert on["workflow_run"]["types"] == ["completed"]


def test_it_acts_only_on_scheduled_runs_in_the_public_repository() -> None:
    cond = " ".join(str(_alert_job().get("if", "")).split())
    assert "github.event.workflow_run.event == 'schedule'" in cond
    assert PUBLIC_REPO_GUARD in cond
    assert "||" not in cond
    for conclusion in ("failure", "timed_out", "startup_failure", "success"):
        assert f'"{conclusion}"' in cond
    for ignored in ("cancelled", "skipped", "neutral"):
        assert f'"{ignored}"' not in cond


def test_only_the_alert_job_may_write_and_only_issues() -> None:
    doc = _alerts()
    assert doc["permissions"] in ({}, {"contents": "read"}), doc["permissions"]
    assert _alert_job()["permissions"] == {"issues": "write"}


def test_it_checks_nothing_out_and_pastes_no_expression_into_the_script() -> None:
    job = _alert_job()
    assert _uses(job) == [], _uses(job)
    (step,) = job["steps"]
    assert "${{" not in step["run"], "event values go through env:, never into the script"
    assert step["env"]["WATCHED"] == "${{ github.event.workflow_run.name }}"


def test_alert_concurrency_is_keyed_on_the_workflow_name_and_commit() -> None:
    """Alerts for one workflow at one main commit share a group; others may overlap.

    The group carries ``github.sha`` (hardening rule 7), so it serializes only alerts for the
    same workflow at the same commit of main. Overlapping alerts at different commits are
    handled by the duplicate check after ``gh issue create`` (tested below).
    """
    conc = _alert_job()["concurrency"]
    assert "github.event.workflow_run.name" in conc["group"]
    assert "github.sha" in conc["group"]
    assert conc["cancel-in-progress"] is False


def test_the_ci_doc_describes_both() -> None:
    doc = (REPO / "docs" / "ci.md").read_text(encoding="utf-8")
    assert "`scheduled-run-alerts.yml`" in doc
    assert "`ci-ok`" in doc
    assert "scheduled-failure" in doc


# ---------------------------------------------------------------------------
# scheduled-run-alerts.yml: the script, executed against a stub `gh`
# ---------------------------------------------------------------------------

#: Records each call on one line (newlines in an argument become a literal ``\n``) and
#: answers the first ``gh issue list`` with ``$GH_LIST`` and any later one with
#: ``$GH_LIST_AFTER`` (default: the same), so a test can model another job's issue appearing.
_STUB_GH = r"""#!/usr/bin/env bash
args="$*"
printf '%s\n' "${args//$'\n'/\\n}" >> "$GH_LOG"
if [ "$1 $2" = "issue list" ]; then
  if [ "$(grep -c '^issue list' "$GH_LOG")" -gt 1 ]; then
    printf '%s' "${GH_LIST_AFTER:-$GH_LIST}"
  else
    printf '%s' "$GH_LIST"
  fi
fi
"""


def _run_alert(
    tmp_path: Path,
    conclusion: str,
    open_issues: list[dict[str, Any]],
    after_create: list[dict[str, Any]] | None = None,
) -> list[str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(_STUB_GH, encoding="utf-8")
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "gh.log"
    log.touch()
    step = _alert_job()["steps"][0]
    env = {
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "GH_LOG": str(log),
        "GH_LIST": json.dumps(open_issues),
        "GH_LIST_AFTER": json.dumps(open_issues if after_create is None else after_create),
        "LABEL": step["env"]["LABEL"],
        "WATCHED": "npm-audit",
        "CONCLUSION": conclusion,
        "RUN_URL": "https://example.invalid/runs/7",
        "RUN_NUMBER": "7",
        "RUN_ATTEMPT": "1",
        "HEAD_SHA": "0" * 40,
    }
    proc = subprocess.run(
        ["bash", "-c", step["run"]],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return [ln for ln in log.read_text(encoding="utf-8").splitlines() if ln]


_TITLE = "Scheduled workflow failing: npm-audit"


@needs_shell
@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "startup_failure"])
def test_a_first_failure_opens_one_labelled_issue(tmp_path: Path, conclusion: str) -> None:
    calls = _run_alert(tmp_path, conclusion, [], after_create=[{"number": 50, "title": _TITLE}])
    assert calls[0].startswith("issue list --state open --label scheduled-failure")
    assert calls[1].startswith("label create scheduled-failure --force")
    assert calls[2].startswith(f"issue create --title {_TITLE} --label scheduled-failure")
    assert "https://example.invalid/runs/7" in calls[2]
    assert f"`{conclusion}`" in calls[2]
    assert calls[3].startswith("issue list --state open --label scheduled-failure")
    assert len(calls) == 4, calls  # the re-list found only the new issue: nothing to close


@needs_shell
def test_a_concurrent_duplicate_is_closed_in_favour_of_the_oldest(tmp_path: Path) -> None:
    """Two alert jobs that both found no issue both create one; the newer ones are closed."""
    after = [
        {"number": 52, "title": _TITLE},
        {"number": 50, "title": _TITLE},
        {"number": 51, "title": _TITLE},
        {"number": 49, "title": "Scheduled workflow failing: pip-audit"},
    ]
    calls = _run_alert(tmp_path, "failure", [], after_create=after)
    closes = [c for c in calls if c.startswith("issue close")]
    assert closes == [
        "issue close 51 --comment Duplicate of #50, which tracks this workflow.",
        "issue close 52 --comment Duplicate of #50, which tracks this workflow.",
    ]


@needs_shell
def test_a_repeated_failure_comments_on_the_open_issue(tmp_path: Path) -> None:
    calls = _run_alert(tmp_path, "failure", [{"number": 41, "title": _TITLE}])
    assert len(calls) == 2
    assert calls[1].startswith("issue comment 41 --body Still failing:")


@needs_shell
def test_only_an_exact_title_match_counts(tmp_path: Path) -> None:
    """Another workflow's issue, or a longer title, is not this workflow's issue."""
    others = [
        {"number": 5, "title": "Scheduled workflow failing: npm-audit-extra"},
        {"number": 6, "title": "Scheduled workflow failing: pip-audit"},
    ]
    calls = _run_alert(tmp_path, "failure", others)
    assert any(c.startswith("issue create") for c in calls)
    assert not any(c.startswith("issue comment") for c in calls)


@needs_shell
def test_a_success_closes_the_open_issue(tmp_path: Path) -> None:
    calls = _run_alert(tmp_path, "success", [{"number": 41, "title": _TITLE}])
    assert len(calls) == 2
    assert calls[1].startswith("issue close 41 --comment Passing again:")


@needs_shell
def test_a_success_closes_a_leftover_duplicate_too(tmp_path: Path) -> None:
    issues = [{"number": 52, "title": _TITLE}, {"number": 41, "title": _TITLE}]
    calls = _run_alert(tmp_path, "success", issues)
    assert [c.split(" --", 1)[0] for c in calls[1:]] == ["issue close 41", "issue close 52"]


@needs_shell
def test_a_success_with_no_open_issue_changes_nothing(tmp_path: Path) -> None:
    assert _run_alert(tmp_path, "success", []) == [
        "issue list --state open --label scheduled-failure --limit 200 --json number,title"
    ]


@needs_shell
def test_a_cancelled_run_changes_nothing(tmp_path: Path) -> None:
    assert len(_run_alert(tmp_path, "cancelled", [{"number": 41, "title": _TITLE}])) == 1
