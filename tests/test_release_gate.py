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

"""The release gate fails closed on a missing or stale mandatory check (issue #219).

A release may publish only when every mandatory check of ``RELEASE_POLICY_V1`` that exists
passed on the tagged commit, in a run on ``main`` that was started before the tag was pushed
and is at most 24 hours old. Everything here runs against a fake GitHub API.
"""

from __future__ import annotations

import base64
import importlib.util
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO / ".github" / "workflows"

_spec = importlib.util.spec_from_file_location(
    "require_green_ci_gate", REPO / "scripts" / "require_green_ci.py"
)
assert _spec and _spec.loader
gate = importlib.util.module_from_spec(_spec)
sys.modules["require_green_ci_gate"] = gate
_spec.loader.exec_module(gate)

CANON = "MSKazemi/novafabric"
SHA = "a41bc49b9bfffc47e1a8f8cc279e0eb41d01b8aa"
OTHER_SHA = "f08ed3ce34b6e3e03481e40a7747d4bc16f64a45"
TAG = "v0.110.0"
NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
TAGGED = NOW - timedelta(minutes=2)
BEFORE = NOW - timedelta(hours=3)

ENFORCED = (
    "ci",
    "collector-ci",
    "pip-audit",
    "npm-audit",
    "license-policy",
    "metadata-store-security-gate",
    "golden-capsule",
    "oci-candidate-scan",
    "helm-candidate-smoke",
)
#: Checks with a workflow run of their own; ``golden-capsule`` is a job of the ``ci`` run.
OWN_RUN = tuple(k for k in ENFORCED if k != "golden-capsule")


def spec_of(key: str) -> Any:
    return next(s for s in gate.RELEASE_POLICY_V1 if s.key == key)


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def run(
    key: str,
    *,
    rid: int | None = None,
    created: datetime = BEFORE,
    status: str = "completed",
    conclusion: str | None = "success",
    branch: str = "main",
    event: str | None = None,
    sha: str = SHA,
) -> dict[str, Any]:
    return {
        "id": rid if rid is not None else 100 + ENFORCED.index(key),
        "status": status,
        "conclusion": conclusion,
        "created_at": iso(created),
        "head_sha": sha,
        "head_branch": branch,
        # A push where the check accepts one; a manual run where it does not.
        "event": event or ("push" if "push" in spec_of(key).events else "workflow_dispatch"),
        "path": spec_of(key).workflow_path,
        "head_repository": {"full_name": CANON},
        "html_url": "https://example.invalid/run",
    }


class Api:
    """A fake GitHub API for one tagged commit; ``runs`` and ``jobs`` are edited by tests."""

    def __init__(self) -> None:
        self.runs: dict[str, list[dict[str, Any]]] = {k: [run(k)] for k in OWN_RUN}
        self.jobs: dict[int, list[dict[str, Any]]] = {}
        for key in OWN_RUN:
            self.jobs[100 + ENFORCED.index(key)] = self.green_jobs(key)
        self.tag_runs: list[dict[str, Any]] = [
            run("ci", rid=900, created=TAGGED, branch=TAG, status="in_progress", conclusion=None)
        ]
        self.compare = "ahead"
        self.version = TAG[1:]
        self.broken: str | None = None
        self.seen: list[str] = []

    @staticmethod
    def green_jobs(key: str) -> list[dict[str, Any]]:
        return [
            {"name": n, "status": "completed", "conclusion": "success"}
            for n in spec_of(key).required_jobs
        ]

    def __call__(self, path: str) -> dict[str, Any]:
        self.seen.append(path)
        if self.broken and self.broken in path:
            raise OSError(f"HTTP 502 for {self.broken}")
        if path.endswith(f"/git/ref/tags/{TAG}"):
            return {"object": {"type": "commit", "sha": SHA}}
        if "/compare/" in path:
            return {"status": self.compare}
        if "/contents/pyproject.toml" in path:
            text = f'[project]\nversion = "{self.version}"\n'
            return {"content": base64.b64encode(text.encode()).decode()}
        if "/actions/workflows/" in path:
            workflow = path.split("/actions/workflows/")[1].split("/")[0]
            items = [
                r
                for key in OWN_RUN
                if spec_of(key).workflow_path.endswith(f"/{workflow}")
                for r in self.runs[key]
            ]
            return {"total_count": len(items), "workflow_runs": items}
        if "/actions/runs?" in path:
            return {"total_count": len(self.tag_runs), "workflow_runs": self.tag_runs}
        if "/actions/runs/" in path:
            items = self.jobs.get(int(path.split("/actions/runs/")[1].split("/")[0]), [])
            return {"total_count": len(items), "jobs": items}
        raise AssertionError(f"unexpected API call {path}")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps = 0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.sleeps += 1


def gate_on(api: Api, *, clock: Clock | None = None, **over: Any) -> Any:
    clock = clock or Clock()
    kwargs: dict[str, Any] = {
        "timeout": 600,
        "grace": 60,
        "interval": 30,
        "clock": clock,
        "sleep": clock.sleep,
        "now": lambda: NOW + timedelta(seconds=clock.now),
    }
    kwargs.update(over)
    return gate.wait_for_release(api, CANON, TAG, SHA, **kwargs)


# ============================ controls ===============================================


def test_every_mandatory_check_fresh_and_green_before_the_tag_passes() -> None:
    result = gate_on(Api())
    assert result.state == "pass", result.message
    for key in ENFORCED:
        assert f"{key}: run" in result.message


def test_the_enforced_set_is_every_mandatory_check() -> None:
    mandatory = tuple(s.key for s in gate.RELEASE_POLICY_V1 if s.level == "mandatory")
    assert tuple(s.key for s in gate.enforced_checks(gate.RELEASE_POLICY_V1)) == mandatory
    assert mandatory == ENFORCED


@pytest.mark.parametrize(
    "spec",
    [s for s in gate.RELEASE_POLICY_V1 if s.level == "mandatory"],
    ids=lambda s: s.key,
)
def test_no_mandatory_check_names_something_nothing_implements(spec: Any) -> None:
    """A listed check needs a workflow that reports its jobs and can run on main before a tag."""
    assert spec.implemented, f"{spec.key}: implement it or take it out of the manifest"
    name = spec.workflow_path.rsplit("/", 1)[-1]
    assert (WORKFLOWS / name).is_file(), spec.workflow_path
    jobs = _workflow(name)["jobs"]
    names = {str(job.get("name", job_id)) for job_id, job in jobs.items()}
    # Matrix jobs report one name per leg; the unit shards are matched by their stem.
    stems = {n.split(" (", 1)[0].split(" ${{", 1)[0] for n in names}
    for job in spec.required_jobs:
        assert job in names or job.split(" (", 1)[0] in stems, f"{spec.key}: no job {job!r}"
    assert spec.required_jobs, f"{spec.key}: names no job"
    accepted = set(spec.events) & set(_triggers(name))
    assert accepted & {"push", "workflow_dispatch"}, f"{spec.key}: cannot run on main on demand"


def test_an_unimplemented_mandatory_check_blocks_and_is_never_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ghost = gate.CheckSpec(
        "ghost", ".github/workflows/ghost.yml", implemented=False, on_failure="BLOCK"
    )
    monkeypatch.setattr(gate, "RELEASE_POLICY_V1", (*gate.RELEASE_POLICY_V1, ghost))
    result = gate_on(Api())
    assert result.state == "fail"
    assert "ghost: mandatory check is not implemented" in result.message
    monkeypatch.setattr(gate, "_utcnow", lambda: NOW)
    ready, lines = gate.pre_tag_report(Api(), CANON, TAG, SHA)
    assert not ready and any("BLOCK" in x and "ghost" in x for x in lines)


@pytest.mark.parametrize("conclusion", ["failure", "skipped", None])
def test_a_ci_run_without_a_successful_golden_capsule_job_fails_that_check(
    conclusion: str | None,
) -> None:
    api = Api()
    api.jobs[100] = [j for j in api.jobs[100] if j["name"] != "golden-capsule"]
    if conclusion:
        api.jobs[100].append(
            {"name": "golden-capsule", "status": "completed", "conclusion": conclusion}
        )
    result = gate_on(api)
    assert result.state == "fail"
    assert "golden-capsule: run 100:" in result.message


@pytest.mark.parametrize("key", ["oci-candidate-scan", "helm-candidate-smoke"])
def test_the_tag_push_run_of_a_publisher_is_not_candidate_evidence(key: str) -> None:
    """release-image.yml runs on the tag push itself; only an earlier run on main counts."""
    api = Api()
    api.runs[key] = [run(key, event="push", created=TAGGED, branch=TAG)]
    result = gate_on(api)
    assert result.state == "fail" and f"{key}: no eligible run" in result.message


_CANDIDATES = ["oci-candidate-scan", "helm-candidate-smoke"]


@pytest.mark.parametrize("key", _CANDIDATES)
def test_the_automatic_push_run_of_a_release_commit_on_main_is_evidence(key: str) -> None:
    api = Api()
    api.runs[key] = [run(key, event="push")]
    assert gate_on(api).state == "pass"


@pytest.mark.parametrize("key", _CANDIDATES)
def test_a_failed_push_run_on_main_blocks(key: str) -> None:
    api = Api()
    api.runs[key] = [run(key, event="push", conclusion="failure")]
    assert gate_on(api).state == "fail"


def test_a_failed_publishing_run_on_the_tag_does_not_block_the_other_publishers() -> None:
    """The tag push run of release-image.yml is the publication, not a candidate scan."""
    key = "oci-candidate-scan"
    api = Api()
    api.runs[key] = [
        run(key, event="push"),
        run(key, rid=401, event="push", created=TAGGED, branch=TAG, conclusion="failure"),
    ]
    assert gate_on(api).state == "pass"


@pytest.mark.parametrize("name", ["release-image.yml", "helm-kind.yml"])
def test_a_release_commit_on_main_starts_the_candidate_run_by_itself(name: str) -> None:
    push = _triggers(name)["push"]
    assert push["branches"] == ["main"]
    assert push["paths"] == ["pyproject.toml", "docs/releases/**"]


@pytest.mark.parametrize(
    "workflow",
    sorted({s.workflow_path for s in gate.RELEASE_POLICY_V1 if s.level == "mandatory"}),
)
def test_every_mandatory_check_runs_when_a_release_commit_reaches_main(workflow: str) -> None:
    """A path filter that misses the release commit leaves no run, and the publish blocks."""
    push = _triggers(Path(workflow).name)["push"]
    assert "main" in push["branches"]
    assert "paths-ignore" not in push
    if "paths" in push:
        assert {"pyproject.toml", "docs/releases/**"} <= set(push["paths"])


def test_the_nightly_helm_smoke_on_main_is_evidence_but_a_nightly_image_scan_is_not() -> None:
    api = Api()
    api.runs["helm-candidate-smoke"] = [run("helm-candidate-smoke", event="schedule")]
    assert gate_on(api).state == "pass"
    api.runs["oci-candidate-scan"] = [run("oci-candidate-scan", event="schedule")]
    assert gate_on(api).state == "fail"


def test_every_mandatory_check_expires_after_24_hours() -> None:
    mandatory = [s for s in gate.RELEASE_POLICY_V1 if s.level == "mandatory"]
    assert [s.max_age_s for s in mandatory] == [24 * 3600] * len(mandatory)


# ============================ missing and stale ======================================


@pytest.mark.parametrize("key", OWN_RUN)
def test_a_missing_mandatory_check_fails_after_the_grace_not_the_timeout(key: str) -> None:
    api, clock = Api(), Clock()
    api.runs[key] = []
    result = gate_on(api, clock=clock)
    assert result.state == "fail"
    assert f"{key}: no eligible run" in result.message
    assert 60 <= clock.now < 600


@pytest.mark.parametrize("key", OWN_RUN)
def test_a_stale_mandatory_check_fails(key: str) -> None:
    api = Api()
    api.runs[key] = [run(key, created=NOW - timedelta(hours=25))]
    result = gate_on(api)
    assert result.state == "fail"
    assert f"{key}: only stale evidence" in result.message


def test_evidence_exactly_24_hours_old_is_not_yet_stale() -> None:
    api = Api()
    api.runs["ci"] = [run("ci", created=NOW - timedelta(hours=24))]
    assert gate_on(api, grace=0).state == "pass"


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", "timed_out", None])
def test_an_unsuccessful_mandatory_check_fails_at_once(conclusion: str | None) -> None:
    api, clock = Api(), Clock()
    api.runs["pip-audit"] = [run("pip-audit", conclusion=conclusion)]
    result = gate_on(api, clock=clock)
    assert result.state == "fail" and "pip-audit" in result.message
    assert clock.sleeps == 0


# ============================ errors and unreadable answers ==========================


@pytest.mark.parametrize(
    "needle",
    [
        "/git/ref/tags/",
        "/compare/",
        "/contents/",
        "/actions/runs?",
        "ci.yml/runs",
        "npm-audit.yml",
        "/actions/runs/100/jobs",
    ],
)
def test_an_api_error_fails(needle: str) -> None:
    api = Api()
    api.broken = needle
    result = gate_on(api)
    assert result.state == "fail"
    assert "502" in result.message


@pytest.mark.parametrize(
    "payload",
    [{}, {"workflow_runs": []}, {"total_count": 5, "workflow_runs": []}, {"message": "nope"}],
    ids=["empty", "no-total", "truncated", "error-body"],
)
def test_an_unreadable_listing_fails(payload: dict[str, Any]) -> None:
    api = Api()
    result = gate_on_fetch(api, lambda p: payload if "pip-audit.yml" in p else api(p))
    assert result.state == "fail" and "pip-audit: evidence unavailable" in result.message


def gate_on_fetch(api: Api, fetch: Any) -> Any:
    clock = Clock()
    return gate.wait_for_release(
        fetch,
        CANON,
        TAG,
        SHA,
        timeout=600,
        grace=60,
        interval=30,
        clock=clock,
        sleep=clock.sleep,
        now=lambda: NOW,
    )


def test_a_run_whose_jobs_are_not_listed_fails() -> None:
    api = Api()
    api.jobs[100] = []
    result = gate_on(api)
    assert result.state == "fail" and "ci:" in result.message


# ============================ another commit, another ref, after the tag =============


def test_a_run_of_another_commit_does_not_count() -> None:
    api = Api()
    api.runs["license-policy"] = [run("license-policy", sha=OTHER_SHA)]
    result = gate_on(api)
    assert result.state == "fail" and "different SHA" in result.message


@pytest.mark.parametrize(
    ("branch", "event"),
    [(TAG, "workflow_dispatch"), (TAG, "push"), ("task/x", "workflow_dispatch")],
)
def test_only_a_run_on_main_is_evidence(branch: str, event: str) -> None:
    api = Api()
    api.runs["ci"] = [run("ci", branch=branch, event=event)]
    result = gate_on(api)
    assert result.state == "fail" and "ci: no eligible run" in result.message


def test_a_run_started_after_the_tag_was_pushed_is_not_evidence() -> None:
    api = Api()
    api.runs["npm-audit"] = [
        run("npm-audit", created=TAGGED + timedelta(seconds=30), event="workflow_dispatch")
    ]
    result = gate_on(api)
    assert result.state == "fail"
    assert "npm-audit: only evidence started after the tag" in result.message


def test_a_green_run_started_after_the_tag_does_not_hide_an_earlier_failure() -> None:
    api = Api()
    api.runs["pip-audit"] = [
        run("pip-audit", conclusion="failure"),
        run("pip-audit", rid=300, created=TAGGED + timedelta(seconds=30)),
    ]
    api.jobs[300] = Api.green_jobs("pip-audit")
    assert gate_on(api).state == "fail"


def test_without_a_tag_push_run_the_tag_time_is_unknown_and_it_fails() -> None:
    api = Api()
    api.tag_runs = []
    result = gate_on(api)
    assert result.state == "fail" and "when v0.110.0 was pushed" in result.message


def test_the_earliest_tag_push_run_dates_the_tag() -> None:
    """A later tag-push run cannot move the deadline forward."""
    api = Api()
    api.tag_runs.append(run("ci", rid=901, created=NOW, branch=TAG))
    api.runs["ci"] = [run("ci", created=NOW - timedelta(minutes=1))]
    assert gate_on(api).state == "fail"


def test_a_failed_run_on_the_tag_itself_still_blocks() -> None:
    api = Api()
    api.runs["collector-ci"].append(
        run("collector-ci", rid=400, created=TAGGED, branch=TAG, conclusion="failure")
    )
    api.jobs[400] = [{"name": "Vulnerability Scan", "status": "completed", "conclusion": "failure"}]
    result = gate_on(api)
    assert result.state == "fail"
    assert "on the tag" in result.message and "Vulnerability Scan" in result.message


# ============================ waiting ================================================


def test_a_run_started_before_the_tag_is_waited_for() -> None:
    api, clock = Api(), Clock()
    going = run("ci", status="in_progress", conclusion=None)
    api.runs["ci"] = [going]

    def finish(seconds: float) -> None:
        clock.sleep(seconds)
        if clock.sleeps == 3:
            api.runs["ci"] = [run("ci")]

    result = gate_on(api, clock=clock, sleep=finish)
    assert result.state == "pass", result.message
    assert clock.sleeps == 3
    # A check that has passed is not asked about again while another is waited for.
    assert sum("npm-audit.yml" in p for p in api.seen) == 1
    # Jobs are read only once the run has finished: once for ci, once for golden-capsule.
    assert sum("/actions/runs/100/jobs" in p for p in api.seen) == 2


def test_a_run_that_never_finishes_fails_at_the_timeout() -> None:
    api, clock = Api(), Clock()
    api.runs["ci"] = [run("ci", status="queued", conclusion=None)]
    result = gate_on(api, clock=clock)
    assert result.state == "fail" and "gave up after 600s" in result.message
    assert clock.now >= 600


def test_evidence_that_goes_stale_while_waiting_fails() -> None:
    api = Api()
    api.runs["pip-audit"] = [run("pip-audit", created=NOW - timedelta(hours=24))]
    api.runs["ci"] = [run("ci", status="in_progress", conclusion=None)]
    result = gate_on(api)
    assert result.state == "fail" and "pip-audit: only stale evidence" in result.message


# ============================ identity ===============================================


@pytest.mark.parametrize("field", ["compare", "version"])
def test_a_tag_that_is_not_a_release_of_main_fails(field: str) -> None:
    api = Api()
    setattr(api, field, "diverged" if field == "compare" else "0.109.0")
    assert gate_on(api).state == "fail"


@pytest.mark.parametrize("tag", ["v0.110.0-rc1", "v1", "main"])
def test_only_a_release_tag_can_be_released(tag: str) -> None:
    api = Api()
    result = gate.wait_for_release(api, CANON, tag, SHA, timeout=1, grace=0, interval=1)
    assert result.state == "fail" and "not a release tag" in result.message
    assert api.seen == []


# ============================ command line ===========================================


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch) -> Any:
    api = Api()
    monkeypatch.setattr(gate, "_github_fetch", lambda token: api)
    monkeypatch.setattr(gate, "_utcnow", lambda: NOW)
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.delenv("GITHUB_REF", raising=False)
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return api


def test_on_a_tag_ref_the_cli_runs_the_release_gate(
    cli: Api, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_REF", f"refs/tags/{TAG}")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    assert gate.main(["--repo", CANON, "--sha", SHA]) == 0
    cli.runs["npm-audit"] = []
    assert gate.main(["--repo", CANON, "--sha", SHA, "--grace", "0"]) == 1
    assert "::error title=Release blocked::" in capsys.readouterr().out


# A run started by hand (workflow_dispatch) on a release tag is judged as the tag push is.
# The publish workflows have no other path to the gate: GITHUB_EVENT_NAME is the only difference.


def _dispatch(monkeypatch: pytest.MonkeyPatch, ref: str) -> list[str]:
    monkeypatch.setenv("GITHUB_REF", ref)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    return ["--repo", CANON, "--sha", SHA, "--grace", "0"]


def test_a_dispatch_on_a_tag_passes_only_when_the_tag_push_would(
    cli: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _dispatch(monkeypatch, f"refs/tags/{TAG}")
    assert gate.main(args) == 0
    cli.runs["npm-audit"] = []  # a mandatory check with no evidence
    assert gate.main(args) == 1


def test_a_dispatch_on_a_tag_after_the_evidence_went_stale_publishes_nothing(
    cli: Api, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A re-run days after the tag was pushed has no fresh evidence, and is refused."""
    args = _dispatch(monkeypatch, f"refs/tags/{TAG}")
    monkeypatch.setattr(gate, "_utcnow", lambda: NOW + timedelta(days=3))
    assert gate.main(args) == 1
    assert "::error title=Release blocked::" in capsys.readouterr().out


@pytest.mark.parametrize("ref", ["refs/heads/main", "refs/heads/task/x", f"refs/tags/{TAG}-rc1"])
def test_a_dispatch_from_a_branch_or_a_non_release_tag_publishes_nothing(
    cli: Api, monkeypatch: pytest.MonkeyPatch, ref: str
) -> None:
    assert gate.main(_dispatch(monkeypatch, ref)) == 1


def test_a_dispatch_on_a_tag_that_points_elsewhere_than_the_run_sha_is_refused(
    cli: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run's own commit must be the commit the tag names."""
    args = _dispatch(monkeypatch, f"refs/tags/{TAG}")
    args[args.index(SHA)] = "b" * 40
    assert gate.main(args) == 1


@pytest.mark.parametrize("ref", ["", "refs/heads/main", "refs/heads/task/x"])
def test_without_a_tag_ref_nothing_may_publish(
    cli: Api, ref: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gate, "wait_for_green", lambda *a, **k: pytest.fail("CI-only path ran"))
    assert gate.main(["--repo", CANON, "--sha", SHA, "--ref", ref]) == 1


def test_ci_only_is_for_a_run_that_publishes_nothing(
    cli: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def green(fetch: Any, repo: str, sha: str, **kwargs: Any) -> Any:
        asked.append(sha)
        return gate.Verdict("pass", "ok")

    monkeypatch.setattr(gate, "wait_for_green", green)
    args = ["--repo", CANON, "--sha", SHA, "--ci-only", "--ref"]
    assert gate.main([*args, "refs/heads/task/x"]) == 0
    assert asked == [SHA]
    assert gate.main([*args, f"refs/tags/{TAG}"]) == 1  # a tag publishes: never CI only
    assert asked == [SHA]


def test_the_pre_tag_check_needs_no_tag_and_passes_on_complete_evidence(
    cli: Api, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.broken = "/git/ref/tags/"  # the tag does not exist yet
    assert gate.main(["--repo", CANON, "--sha", SHA, "--pre-tag", TAG]) == 0
    assert "ready to tag" in capsys.readouterr().out


@pytest.mark.parametrize("state", ["missing", "stale", "running", "off-main"])
def test_the_pre_tag_check_refuses_until_every_check_is_in(
    cli: Api, state: str, capsys: pytest.CaptureFixture[str]
) -> None:
    if state == "missing":
        cli.runs["collector-ci"] = []
    elif state == "stale":
        cli.runs["collector-ci"] = [run("collector-ci", created=NOW - timedelta(days=2))]
    elif state == "running":
        cli.runs["collector-ci"] = [run("collector-ci", status="queued", conclusion=None)]
    else:
        cli.compare = "behind"
    assert gate.main(["--repo", CANON, "--sha", SHA, "--pre-tag", TAG]) == 1
    out = capsys.readouterr().out
    assert "do not tag" in out
    if state in ("missing", "stale"):
        assert "gh workflow run collector-ci.yml --ref main" in out


def test_the_pre_tag_check_lists_every_mandatory_check_and_skips_none(
    cli: Api, capsys: pytest.CaptureFixture[str]
) -> None:
    assert gate.main(["--repo", CANON, "--sha", SHA, "--pre-tag", TAG]) == 0
    out = capsys.readouterr().out
    for key in ENFORCED:
        assert f"{key}: run" in out
    assert "skipped" not in out.lower()


@pytest.mark.parametrize("args", [["--pre-tag", "0.110.0"], ["--pre-tag", ""]])
def test_the_pre_tag_check_exits_2_when_it_cannot_tell(cli: Api, args: list[str]) -> None:
    assert gate.main(["--repo", CANON, "--sha", SHA, *args]) == 2


# ============================ wiring =================================================


def _workflow(name: str) -> dict[str, Any]:
    return dict(yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8")))


def _triggers(name: str) -> dict[str, Any]:
    doc: dict[Any, Any] = _workflow(name)
    return dict(doc.get("on", doc.get(True)))


@pytest.mark.parametrize("key", ENFORCED)
def test_every_enforced_check_can_be_run_on_main_before_the_tag(key: str) -> None:
    """A path-filtered workflow without a manual trigger would make some releases impossible."""
    spec = spec_of(key)
    assert "workflow_dispatch" in spec.events
    assert "workflow_dispatch" in _triggers(spec.workflow_path.rsplit("/", 1)[-1])


def test_the_reusable_gate_checks_everything_unless_told_nothing_is_published() -> None:
    declared = _triggers("require-green-ci.yml")["workflow_call"]["inputs"]["publishes"]
    assert declared == {**declared, "type": "boolean", "default": True}
    job = _workflow("require-green-ci.yml")["jobs"]["ci-green"]
    step = job["steps"][-1]
    assert step["env"]["PUBLISHES"] == "${{ inputs.publishes }}"
    assert '[ "$PUBLISHES" = "false" ]' in step["run"]


@pytest.mark.parametrize("name", ["release.yml", "publish-chart.yml"])
def test_a_publisher_cannot_ask_for_less_than_the_full_gate(name: str) -> None:
    assert "with" not in _workflow(name)["jobs"]["ci-green"]


def test_only_the_image_scan_from_a_branch_publishes_nothing() -> None:
    gate_job = _workflow("release-image.yml")["jobs"]["ci-green"]
    assert gate_job["with"] == {"publishes": "${{ startsWith(github.ref, 'refs/tags/v') }}"}


# ============================ jobs of a run ==========================================


def test_a_failed_job_is_not_hidden_by_a_green_job_of_the_same_name() -> None:
    api = Api()
    rid = 100 + ENFORCED.index("ci")
    first = api.jobs[rid][0]
    api.jobs[rid].insert(0, {**first, "conclusion": "failure"})
    result = gate_on(api)
    assert result.state == "fail" and f"{first['name']!r} concluded 'failure'" in result.message


def test_a_job_that_has_not_completed_does_not_pass_on_its_conclusion() -> None:
    api = Api()
    api.jobs[100 + ENFORCED.index("ci")][0]["status"] = "in_progress"
    result = gate_on(api)
    assert result.state == "fail" and "is 'in_progress'" in result.message


# ============================ publish deadline =======================================
# "Re-run failed jobs" keeps the passed gate job, so the gate's freshness rule is not asked
# again. The gate records until when its pass may be published from, and every publishing
# job refuses after that.

ALLOWANCE = timedelta(hours=3)
DEADLINE_ENV = "${{ needs.ci-green.outputs.publish-before }}"


def test_a_pass_may_be_published_from_while_its_oldest_evidence_is_fresh() -> None:
    api = Api()
    oldest = NOW - timedelta(hours=10)
    api.runs["pip-audit"] = [run("pip-audit", created=oldest)]
    result = gate_on(api)
    assert result.state == "pass"
    assert result.publish_before == oldest + timedelta(hours=24)


def test_a_pass_on_nearly_stale_evidence_still_leaves_the_pipeline_time_to_finish() -> None:
    api = Api()
    api.runs["pip-audit"] = [run("pip-audit", created=NOW - timedelta(hours=23, minutes=59))]
    result = gate_on(api)
    assert result.state == "pass"
    assert result.publish_before == NOW + ALLOWANCE


def test_a_failed_gate_records_no_deadline() -> None:
    api = Api()
    api.runs["npm-audit"] = []
    assert gate_on(api, grace=0).publish_before is None


def test_the_cli_writes_the_deadline_only_when_the_gate_passes(
    cli: Api, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    args = _dispatch(monkeypatch, f"refs/tags/{TAG}")
    cli.runs["pip-audit"] = [run("pip-audit", created=NOW - timedelta(hours=10))]
    assert gate.main(args) == 0
    expected = int((NOW + timedelta(hours=14)).timestamp())
    assert output.read_text(encoding="utf-8") == f"publish-before={expected}\n"
    output.unlink()
    cli.runs["npm-audit"] = []
    assert gate.main(args) == 1
    assert not output.exists()


def test_the_reusable_gate_hands_the_deadline_to_its_caller() -> None:
    called = _triggers("require-green-ci.yml")["workflow_call"]
    assert called["outputs"]["publish-before"]["value"] == (
        "${{ jobs.ci-green.outputs.publish-before }}"
    )
    job = _workflow("require-green-ci.yml")["jobs"]["ci-green"]
    assert job["outputs"] == {"publish-before": "${{ steps.gate.outputs.publish-before }}"}
    assert job["steps"][-1]["id"] == "gate"


#: (workflow, job, what in a step's `uses` or `run` publishes)
PUBLISHERS = (
    ("release.yml", "github-release", ("gh release create", "gh release upload")),
    ("publish-pypi.yml", "publish", ("pypa/gh-action-pypi-publish",)),
    ("publish-chart.yml", "chart", ("helm registry login", "helm push", "cosign sign")),
    (
        "release-image.yml",
        "image",
        ("docker/login-action", "release_image.py promote", "release_image.py tag"),
    ),
)


def _deadline_step(workflow: str, job: str) -> tuple[int, dict[str, Any]]:
    steps = _workflow(workflow)["jobs"][job]["steps"]
    found = [(i, s) for i, s in enumerate(steps) if "PUBLISH_BEFORE" in (s.get("env") or {})]
    assert len(found) == 1, f"{workflow}::{job} needs exactly one publish deadline step"
    return found[0]


@pytest.mark.parametrize(("workflow", "job", "markers"), PUBLISHERS)
def test_every_publishing_job_checks_the_deadline_before_it_publishes(
    workflow: str, job: str, markers: tuple[str, ...]
) -> None:
    definition = _workflow(workflow)["jobs"][job]
    needs = definition["needs"]
    assert "ci-green" in ([needs] if isinstance(needs, str) else needs)
    index, step = _deadline_step(workflow, job)
    assert step["env"]["PUBLISH_BEFORE"] == DEADLINE_ENV
    assert "continue-on-error" not in step
    # Only the image job has a publish-nothing mode, which has no deadline to check.
    tag_only = "startsWith(github.ref, 'refs/tags/v')"
    assert step.get("if") == (tag_only if workflow == "release-image.yml" else None)
    publishing = [
        i
        for i, s in enumerate(definition["steps"])
        if any(m in f"{s.get('uses', '')}\n{s.get('run', '')}" for m in markers)
    ]
    assert publishing and index < min(publishing)


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(("workflow", "job", "markers"), PUBLISHERS)
@pytest.mark.parametrize(
    ("deadline", "allowed"),
    [
        ("4102444800", True),  # 2100
        ("1000000000", False),  # 2001
        ("", False),
        ("soon", False),
        ("4102444800 -o 1", False),
    ],
)
def test_the_deadline_step_publishes_only_before_a_recorded_deadline(
    workflow: str, job: str, markers: tuple[str, ...], deadline: str, allowed: bool
) -> None:
    _, step = _deadline_step(workflow, job)
    done = subprocess.run(  # noqa: S603 - the committed workflow step, fixed shell
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],  # noqa: S607
        env={"PATH": os.environ["PATH"], "PUBLISH_BEFORE": deadline},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert (done.returncode == 0) is allowed, done.stdout + done.stderr


# ============================ the built wheel, for every channel =====================
# publish-pypi.yml installs and runs the wheel it is about to upload. The image, chart and
# GitHub Release wait for that one result, so a wheel that does not work releases nothing.

SMOKE = "Smoke the built wheel"
PYPI_PATH = ".github/workflows/publish-pypi.yml"


def pypi_run(**over: Any) -> dict[str, Any]:
    """The publish-pypi run that pushing the tag started; still going, as it usually is."""
    return {
        "id": 500,
        "status": "in_progress",
        "conclusion": None,
        "created_at": iso(TAGGED),
        "head_sha": SHA,
        "head_branch": TAG,
        "event": "push",
        "path": PYPI_PATH,
        "head_repository": {"full_name": CANON},
        "html_url": "https://example.invalid/pypi",
    } | over


def smoke_job(status: str = "completed", conclusion: str | None = "success") -> dict[str, Any]:
    return {"name": SMOKE, "status": status, "conclusion": conclusion}


class PyPi:
    """The runs of publish-pypi.yml and their jobs; ``later`` edits them after a sleep."""

    def __init__(self, runs: list[dict[str, Any]] | None = None) -> None:
        self.runs = [pypi_run()] if runs is None else runs
        self.jobs: dict[int, list[dict[str, Any]]] = {500: [smoke_job()]}
        self.broken = False

    def __call__(self, path: str) -> dict[str, Any]:
        if self.broken:
            raise OSError("HTTP 502")
        if "/actions/workflows/publish-pypi.yml/runs?" in path:
            assert f"head_sha={SHA}" in path
            return {"total_count": len(self.runs), "workflow_runs": self.runs}
        if "/actions/runs/" in path:
            items = self.jobs.get(int(path.split("/actions/runs/")[1].split("/")[0]), [])
            return {"total_count": len(items), "jobs": items}
        raise AssertionError(f"unexpected API call {path}")


def smoke_on(api: PyPi, *, clock: Clock | None = None, later: Any = None, **over: Any) -> Any:
    clock = clock or Clock()

    def sleep(seconds: float) -> None:
        clock.sleep(seconds)
        if later:
            later(api)

    kwargs: dict[str, Any] = {
        "timeout": 600,
        "grace": 60,
        "interval": 30,
        "clock": clock,
        "sleep": sleep,
    }
    kwargs.update(over)
    return gate.wait_for_wheel_smoke(api, CANON, TAG, SHA, **kwargs)


def test_a_passed_smoke_of_this_tags_wheel_passes_while_pypi_is_still_running() -> None:
    clock = Clock()
    result = smoke_on(PyPi(), clock=clock)
    assert result.state == "pass", result.message
    assert clock.sleeps == 0


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", "timed_out", None])
def test_a_smoke_that_did_not_succeed_fails_at_once(conclusion: str | None) -> None:
    api = PyPi()
    api.jobs[500] = [smoke_job(conclusion=conclusion)]
    clock = Clock()
    result = smoke_on(api, clock=clock)
    assert result.state == "fail" and SMOKE in result.message
    assert clock.sleeps == 0


def test_a_green_job_does_not_hide_a_failed_one_of_the_same_name() -> None:
    api = PyPi()
    api.jobs[500] = [smoke_job(conclusion="failure"), smoke_job()]
    assert smoke_on(api).state == "fail"


@pytest.mark.parametrize("conclusion", ["success", "failure", "cancelled"])
def test_a_finished_run_without_the_smoke_job_fails(conclusion: str) -> None:
    api = PyPi([pypi_run(status="completed", conclusion=conclusion)])
    api.jobs[500] = [{"name": "Build distribution", "status": "completed", "conclusion": "success"}]
    clock = Clock()
    assert smoke_on(api, clock=clock).state == "fail"
    assert clock.sleeps == 0


@pytest.mark.parametrize("jobs", [[], [smoke_job("queued", None)], [smoke_job("in_progress", None)]])
def test_a_smoke_still_to_finish_is_waited_for_past_the_grace(jobs: list[dict[str, Any]]) -> None:
    api = PyPi()
    api.jobs[500] = jobs
    clock = Clock()

    def finish(a: PyPi) -> None:
        if clock.now >= 120:
            a.jobs[500] = [smoke_job()]

    result = smoke_on(api, clock=clock, later=finish)
    assert result.state == "pass" and clock.now == 120


def test_a_smoke_that_never_finishes_fails_at_the_timeout() -> None:
    api = PyPi()
    api.jobs[500] = []
    clock = Clock()
    result = smoke_on(api, clock=clock)
    assert result.state == "fail" and "gave up" in result.message
    assert clock.now == 600


@pytest.mark.parametrize(
    "other",
    [
        {"head_branch": "main"},
        {"head_branch": "v0.109.0"},
        {"head_sha": OTHER_SHA},
        {"event": "pull_request"},
        {"path": ".github/workflows/ci.yml"},
        {"head_repository": {"full_name": "someone/novafabric"}},
        {"head_repository": None},
    ],
    ids=["branch", "other-tag", "sha", "event", "workflow", "fork", "no-repo"],
)
def test_a_run_that_is_not_this_releases_is_no_evidence(other: dict[str, Any]) -> None:
    clock = Clock()
    result = smoke_on(PyPi([pypi_run(**other)]), clock=clock)
    assert result.state == "fail" and "no publish-pypi.yml run" in result.message
    assert clock.now == 60  # the grace, not the timeout


def test_the_newest_run_of_the_tag_decides() -> None:
    newer = pypi_run(id=501, created_at=iso(NOW), event="workflow_dispatch")
    api = PyPi([pypi_run(), newer])
    api.jobs[501] = [smoke_job(conclusion="failure")]
    assert smoke_on(api).state == "fail"
    api.jobs = {500: [smoke_job(conclusion="failure")], 501: [smoke_job()]}
    assert smoke_on(api).state == "pass"


def test_an_api_error_or_an_unreadable_answer_is_no_smoke() -> None:
    api = PyPi()
    api.broken = True
    assert smoke_on(api).state == "fail"
    assert smoke_on(PyPi([pypi_run(created_at="yesterday")])).state == "fail"
    api = PyPi()
    api.jobs[500] = [{"name": SMOKE}]
    assert smoke_on(api).state == "fail"


@pytest.mark.parametrize("tag", ["v0.110.0-rc1", "main"])
def test_only_a_release_tag_has_a_wheel_to_wait_for(tag: str) -> None:
    result = gate.wait_for_wheel_smoke(PyPi(), CANON, tag, SHA, timeout=1, grace=0, interval=1)
    assert result.state == "fail" and "not a release tag" in result.message


@pytest.mark.parametrize(
    ("ref", "conclusion", "code"),
    [
        (f"refs/tags/{TAG}", "success", 0),
        (f"refs/tags/{TAG}", "failure", 1),
        ("refs/heads/main", "success", 1),
        ("", "success", 1),
    ],
)
def test_the_cli_waits_for_the_smoke_only_on_a_release_tag(
    cli: Api, monkeypatch: pytest.MonkeyPatch, ref: str, conclusion: str, code: int
) -> None:
    api = PyPi()
    api.jobs[500] = [smoke_job(conclusion=conclusion)]
    monkeypatch.setattr(gate, "_github_fetch", lambda token: api)
    argv = ["--repo", CANON, "--sha", SHA, "--ref", ref, "--wheel-smoke", "--grace", "0"]
    assert gate.main(argv) == code


def test_the_script_waits_for_the_job_that_publish_pypi_runs() -> None:
    assert gate.WHEEL_SMOKE_WORKFLOW == "publish-pypi.yml"
    jobs = _workflow(gate.WHEEL_SMOKE_WORKFLOW)["jobs"]
    assert jobs["smoke"]["name"] == gate.WHEEL_SMOKE_JOB == SMOKE


def test_the_reusable_gate_waits_for_the_wheel_unless_told_not_to() -> None:
    declared = _triggers("require-green-ci.yml")["workflow_call"]["inputs"]["wheel-smoke"]
    assert declared == {**declared, "type": "boolean", "default": True}
    jobs = _workflow("require-green-ci.yml")["jobs"]
    assert set(jobs) == {"ci-green", "wheel-smoke"}
    job = jobs["wheel-smoke"]
    assert job["needs"] == "ci-green"
    assert " ".join(job["if"].split()) == (
        "github.repository == 'MSKazemi/novafabric' && inputs.publishes && inputs.wheel-smoke"
    )
    assert job["permissions"] == {"actions": "read", "contents": "read"}
    assert "continue-on-error" not in job
    assert not any(s.get("continue-on-error") or s.get("if") for s in job["steps"])
    assert "scripts/require_green_ci.py" in job["steps"][-1]["run"]
    assert "--wheel-smoke" in job["steps"][-1]["run"]


@pytest.mark.parametrize(
    ("workflow", "job"),
    [p[:2] for p in PUBLISHERS if p[0] != "publish-pypi.yml"],
)
def test_every_other_channel_waits_for_the_smoked_wheel(workflow: str, job: str) -> None:
    jobs = _workflow(workflow)["jobs"]
    assert "wheel-smoke" not in jobs["ci-green"].get("with", {})  # the default: wait
    needs = jobs[job]["needs"]
    assert "ci-green" in ([needs] if isinstance(needs, str) else needs)
    assert "always()" not in str(jobs[job].get("if"))


def test_pypi_runs_the_smoke_itself_and_so_does_not_wait_for_it() -> None:
    jobs = _workflow("publish-pypi.yml")["jobs"]
    # Waiting for its own later job would never end.
    assert jobs["ci-green"]["with"] == {"wheel-smoke": False}
    assert "smoke" in jobs["publish"]["needs"]
