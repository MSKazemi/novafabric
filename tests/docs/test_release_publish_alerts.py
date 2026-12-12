"""``release-publish-alerts.yml`` turns a failed tag-push publish run into an issue (#221).

v0.111.0 shipped with its Helm chart push failed and no signed manifest, and nothing said so:
``scheduled-run-alerts.yml`` reacts only to scheduled runs. This guard keeps the new workflow
watching exactly the workflows that publish on a ``v*`` tag, acting only on tag pushes, writing
nothing but issues, and runs its script against a stub ``gh``.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from docs._workflow_files import public_workflow_paths

REPO = Path(__file__).resolve().parents[2]
ALERTS = REPO / ".github" / "workflows" / "release-publish-alerts.yml"
PUBLIC_REPO_GUARD = "github.repository == 'MSKazemi/novafabric'"

_HAVE_SHELL = shutil.which("bash") is not None and shutil.which("jq") is not None
needs_shell = pytest.mark.skipif(not _HAVE_SHELL, reason="needs bash and jq on PATH")


def _load(path: Path) -> dict[Any, Any]:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(doc, dict)
    return doc


def _on(doc: dict[Any, Any]) -> Any:
    return doc.get("on", doc.get(True))  # PyYAML reads the bare key `on` as True


def _alert_job() -> dict[str, Any]:
    (job,) = _load(ALERTS)["jobs"].values()
    return job


def _tag_publishing_workflow_names() -> set[str]:
    """Names of the workflows that start on a ``v*`` tag push and publish a channel."""
    names = set()
    for path in public_workflow_paths(REPO):
        doc = _load(path)
        on = _on(doc)
        tags = (on.get("push") or {}).get("tags") if isinstance(on, dict) else None
        if tags and "v*" in tags and path.name.startswith(("publish-", "release")):
            names.add(str(doc["name"]))
    return names


def test_the_watched_list_is_every_workflow_that_publishes_on_a_tag() -> None:
    on = _on(_load(ALERTS))
    assert set(on) == {"workflow_run"}, on
    watched = on["workflow_run"]["workflows"]
    published = _tag_publishing_workflow_names()
    assert len(watched) == len(set(watched)), watched
    assert len(published) >= 4, published  # not vacuous: pypi, chart, image, release
    assert set(watched) == published, (
        "workflow_run matches workflows by their `name:`. "
        f"Not watched: {sorted(published - set(watched))}; "
        f"not a tag-publishing workflow: {sorted(set(watched) - published)}"
    )
    assert on["workflow_run"]["types"] == ["completed"]


def test_it_acts_only_on_failed_tag_pushes_in_the_public_repository() -> None:
    cond = " ".join(str(_alert_job().get("if", "")).split())
    assert PUBLIC_REPO_GUARD in cond
    assert "github.event.workflow_run.event == 'push'" in cond
    assert "startsWith(github.event.workflow_run.head_branch, 'v')" in cond
    assert "||" not in cond
    for conclusion in ("failure", "timed_out", "startup_failure"):
        assert f'"{conclusion}"' in cond
    for ignored in ("success", "cancelled", "skipped", "neutral"):
        assert f'"{ignored}"' not in cond


def test_only_the_alert_job_may_write_and_only_issues() -> None:
    doc = _load(ALERTS)
    assert doc["permissions"] in ({}, {"contents": "read"}), doc["permissions"]
    assert _alert_job()["permissions"] == {"issues": "write"}


def test_it_checks_nothing_out_and_pastes_no_expression_into_the_script() -> None:
    job = _alert_job()
    assert [s for s in job["steps"] if s.get("uses")] == []
    (step,) = job["steps"]
    assert "${{" not in step["run"], "event values go through env:, never into the script"
    assert step["env"]["WATCHED"] == "${{ github.event.workflow_run.name }}"
    assert step["env"]["TAG"] == "${{ github.event.workflow_run.head_branch }}"


def test_concurrency_is_keyed_on_workflow_tag_and_commit() -> None:
    conc = _alert_job()["concurrency"]
    for part in (
        "github.event.workflow_run.name",
        "github.event.workflow_run.head_branch",
        "github.sha",
    ):
        assert part in conc["group"], part
    assert conc["cancel-in-progress"] is False


def test_the_alert_never_closes_an_issue_for_a_success() -> None:
    """Repairing a half-published release is a human decision: only duplicates are closed."""
    run = _alert_job()["steps"][0]["run"]
    assert run.count("gh issue close") == 1
    assert "Duplicate of" in run


def test_the_ci_doc_lists_the_workflow() -> None:
    doc = (REPO / "docs" / "ci.md").read_text(encoding="utf-8")
    assert "`release-publish-alerts.yml`" in doc
    assert "release-publish-failure" in doc


# ---------------------------------------------------------------------------
# the script, executed against a stub `gh`
# ---------------------------------------------------------------------------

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

_TITLE = "Release publish failed: Publish Helm chart v0.111.0"


def _run_alert(
    tmp_path: Path,
    open_issues: list[dict[str, Any]],
    after_create: list[dict[str, Any]] | None = None,
    tag: str = "v0.111.0",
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
        "WATCHED": "Publish Helm chart",
        "TAG": tag,
        "CONCLUSION": "failure",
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


@needs_shell
def test_a_first_failure_opens_one_labelled_issue_naming_workflow_and_tag(tmp_path: Path) -> None:
    calls = _run_alert(tmp_path, [], after_create=[{"number": 50, "title": _TITLE}])
    assert calls[0].startswith("issue list --state open --label release-publish-failure")
    assert calls[1].startswith("label create release-publish-failure --force")
    assert calls[2].startswith(f"issue create --title {_TITLE} --label release-publish-failure")
    assert "v0.111.0" in calls[2]
    assert len(calls) == 4, calls  # list, label, create, re-list; nothing closed


@needs_shell
def test_a_repeated_failure_comments_on_the_open_issue(tmp_path: Path) -> None:
    calls = _run_alert(tmp_path, [{"number": 50, "title": _TITLE}])
    assert [c.split()[1] for c in calls] == ["list", "comment"], calls
    assert calls[1].startswith("issue comment 50 --body Still failing:")


@needs_shell
def test_another_tag_or_workflow_is_a_different_issue(tmp_path: Path) -> None:
    other = [{"number": 9, "title": "Release publish failed: Publish Helm chart v0.110.0"}]
    calls = _run_alert(tmp_path, other, after_create=[*other, {"number": 51, "title": _TITLE}])
    assert any(c.startswith("issue create") for c in calls), calls
    assert not any(c.startswith("issue comment") for c in calls), calls


@needs_shell
def test_a_concurrent_duplicate_is_closed_in_favour_of_the_oldest(tmp_path: Path) -> None:
    calls = _run_alert(
        tmp_path,
        [],
        after_create=[{"number": 60, "title": _TITLE}, {"number": 50, "title": _TITLE}],
    )
    closes = [c for c in calls if c.startswith("issue close")]
    assert len(closes) == 1 and closes[0].startswith("issue close 60 --comment Duplicate of #50"), (
        calls
    )
