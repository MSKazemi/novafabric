"""The deployment matrix names only workflows and files that exist (issue #242).

``docs/ops/deployment-matrix.md`` tells operators which CI job exercises each deployment
path. That page went stale within days of being written: workflows it called "in review"
landed on ``main`` and it kept saying nothing installed the chart into a cluster after
``helm-kind.yml`` did. These checks read the page as text and catch the two mechanical
ways it drifts:

* a workflow file or repository path it names in backticks no longer exists;
* a workflow it lists as "in review" (added by an open pull request) has landed, so the
  row that calls it unavailable is now wrong and must be rewritten. This one skips with
  the rows to rewrite rather than failing, so a held pull request can merge cleanly.

They do not judge whether a cell is true; a reviewer still has to read the workflow.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PAGE = REPO / "docs" / "ops" / "deployment-matrix.md"
WORKFLOWS = REPO / ".github" / "workflows"

# Workflows that open pull requests add. The page says they are not on `main`; when one
# lands, update the page's rows for that path and remove the name from this set.
IN_REVIEW_WORKFLOWS: frozenset[str] = frozenset()

# Workflows that were renamed. The page still names them for history: the signing identity of
# the releases they published, and the run evidence of those releases.
RETIRED_WORKFLOWS = frozenset({"publish-image.yml"})  # now release-image.yml (up to v0.109.0)

# Bare `*.yaml` names on the page that are configuration files, not workflows.
NOT_WORKFLOWS = frozenset({"server.yaml", "values-production.yaml"})

# Paths the page names that are generated on the operator's host and never tracked.
GENERATED_PATHS = frozenset({"deploy/docker/.env"})

_BACKTICKED = re.compile(r"`([^`\s]+)`")
_WORKFLOW_NAME = re.compile(r"[\w.-]+\.ya?ml")
_REPO_PATH = re.compile(r"(?:\.github|collector|deploy|scripts|src|tests|ui)/[^\s]*")


def _backticked() -> set[str]:
    return set(_BACKTICKED.findall(PAGE.read_text(encoding="utf-8")))


def test_every_named_workflow_exists() -> None:
    named = (
        {t for t in _backticked() if _WORKFLOW_NAME.fullmatch(t)}
        - NOT_WORKFLOWS
        - RETIRED_WORKFLOWS
    )
    missing = sorted(
        name for name in named - IN_REVIEW_WORKFLOWS if not (WORKFLOWS / name).is_file()
    )
    assert not missing, (
        f"{PAGE.relative_to(REPO)} names workflow files that do not exist in "
        f".github/workflows/: {missing}. Fix the row, or add the name to "
        "IN_REVIEW_WORKFLOWS if an open pull request adds it."
    )


def test_in_review_workflows_have_not_landed() -> None:
    # A skip, not a failure: a held pull request that adds one of these workflows was
    # branched before this page existed, and merging it must not turn `main` red. The
    # skip reason names the rows to rewrite, so the drift stays visible in the test report.
    landed = sorted(name for name in IN_REVIEW_WORKFLOWS if (WORKFLOWS / name).is_file())
    if landed:
        pytest.skip(
            f"{landed} now exist, but {PAGE.relative_to(REPO)} still lists them as in review: "
            "rewrite the 'OpenTofu single-host module' row (Platform and access), the "
            "'OpenTofu single-host module' row (Operations and evidence) and the Cloud providers rows from the "
            "merged workflow, then remove the names from IN_REVIEW_WORKFLOWS."
        )


def test_in_review_workflows_are_still_named_on_the_page() -> None:
    stale = sorted(IN_REVIEW_WORKFLOWS - _backticked())
    assert not stale, f"IN_REVIEW_WORKFLOWS lists {stale}, which the page no longer names"


def test_every_named_repository_path_exists() -> None:
    missing = []
    for token in sorted(_backticked()):
        if not _REPO_PATH.fullmatch(token) or token in GENERATED_PATHS:
            continue
        if "*" in token:  # a path filter such as `deploy/**`, not one file
            continue
        if not (REPO / token).exists():
            missing.append(token)
    assert not missing, f"{PAGE.relative_to(REPO)} names paths that do not exist: {missing}"


def test_the_guard_reads_a_real_page() -> None:
    # A vacuous pass (an empty or moved page) would make every check above meaningless.
    tokens = _backticked()
    assert "helm-kind.yml" in tokens
    assert "ci.yml" in tokens
    assert any(_REPO_PATH.fullmatch(t) for t in tokens)


def test_a_retired_workflow_is_really_gone() -> None:
    """A name listed as retired must not exist again; otherwise the exemption hides a real row."""
    back = sorted(name for name in RETIRED_WORKFLOWS if (WORKFLOWS / name).exists())
    assert not back, f"retired workflow names exist again in .github/workflows/: {back}"


def test_the_uv_row_matches_the_dockerfile_pin() -> None:
    """The matrix kept an old ``uv`` version after every pin had moved (#242)."""
    dockerfile = (REPO / "deploy" / "docker" / "Dockerfile").read_text(encoding="utf-8")
    pinned = re.search(r"^FROM ghcr\.io/astral-sh/uv:([\d.]+)@", dockerfile, re.MULTILINE)
    assert pinned, "the Dockerfile no longer pins a uv stage"
    row = re.search(r"^\| `uv` \| ([\d.]+) \|", PAGE.read_text(encoding="utf-8"), re.MULTILINE)
    assert row, "the matrix no longer has a `uv` version row"
    assert row.group(1) == pinned.group(1), "update the `uv` row in deployment-matrix.md"
