# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""A manual run from a branch or commit must not be able to reach a publishing job.

The release gate already fails such a run, and the publishing jobs ``need`` it. This guard
holds the second lock, in the workflow file itself: a job of a release workflow that holds a
permission to publish refuses any ref that is not a ``v*`` tag, on the job or, where the job
also has a publish-nothing mode (the image scan), on every step that publishes.

A manual run uses the workflow file of the ref it starts on, so a branch that edits the file
can remove both locks. Only the environment rules (a maintainer setting) cover that.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
RELEASE_WORKFLOWS = ("release.yml", "publish-pypi.yml", "release-image.yml", "publish-chart.yml")
TAG_ONLY = "startsWith(github.ref, 'refs/tags/v')"
WRITE_SCOPES = ("contents", "packages", "id-token", "attestations")
#: What turns a step of the image job into a publication.
PUBLISHING_STEP = (
    "docker/login-action",
    "release_image.py promote",
    "release_image.py tag",
    "cosign sign",
    "actions/attest-build-provenance",
)


def _workflow(name: str) -> dict[Any, Any]:
    return dict(yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8")))


def _manual(name: str) -> bool:
    doc = _workflow(name)
    return "workflow_dispatch" in (doc.get("on", doc.get(True)) or {})


def _publishing_jobs() -> list[tuple[str, str]]:
    """Jobs of the manually startable release workflows that may write something outward."""
    return [
        (name, job_name)
        for name in RELEASE_WORKFLOWS
        if _manual(name)
        for job_name, job in _workflow(name)["jobs"].items()
        if any((job.get("permissions") or {}).get(scope) == "write" for scope in WRITE_SCOPES)
    ]


def _requires_tag(condition: object) -> bool:
    """Is the tag test a top-level conjunct that nothing can override?"""
    text = " ".join(str(condition or "").split())
    if "||" in text or any(f in text for f in ("always()", "failure()", "cancelled()")):
        return False
    return TAG_ONLY in [part.strip() for part in text.split("&&")]


def test_the_release_workflow_without_a_manual_trigger_runs_on_tags_alone() -> None:
    doc = _workflow("release.yml")
    assert doc.get("on", doc.get(True)) == {"push": {"tags": ["v*"]}}


def test_the_publishing_jobs_are_found() -> None:
    assert set(_publishing_jobs()) >= {
        ("publish-pypi.yml", "build"),
        ("publish-pypi.yml", "publish"),
        ("publish-chart.yml", "chart"),
        ("release-image.yml", "image"),
    }


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        (TAG_ONLY, True),
        (f"github.repository == 'o/r' && {TAG_ONLY}", True),
        (f"github.repository == 'o/r' || {TAG_ONLY}", False),
        (f"always() && {TAG_ONLY}", False),
        (f"!{TAG_ONLY}", False),
        ("github.repository == 'o/r'", False),
        (None, False),
    ],
)
def test_what_counts_as_requiring_a_tag(condition: str | None, expected: bool) -> None:
    assert _requires_tag(condition) is expected


@pytest.mark.parametrize(("workflow", "job_name"), _publishing_jobs())
def test_a_publishing_job_refuses_a_ref_that_is_not_a_release_tag(
    workflow: str, job_name: str
) -> None:
    job = _workflow(workflow)["jobs"][job_name]
    if _requires_tag(job.get("if")):
        return
    # The one job with a publish-nothing mode: then each publishing step carries the test.
    assert (workflow, job_name) == ("release-image.yml", "image"), (
        f"{workflow}::{job_name} can publish but its `if` does not require a v* tag: "
        f"{job.get('if')!r}"
    )
    steps = [
        s
        for s in job["steps"]
        if any(m in f"{s.get('uses', '')}\n{s.get('run', '')}" for m in PUBLISHING_STEP)
        and "cosign-installer" not in str(s.get("uses", ""))
    ]
    assert len(steps) >= len(PUBLISHING_STEP)
    for step in steps:
        condition = " ".join(str(step.get("if", "")).split())
        assert "||" not in condition and TAG_ONLY in condition.split(" && "), step.get("name")
