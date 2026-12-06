"""publish-chart.yml pushes the chart only after the Kind lifecycle passed (#224).

The `kind` job calls helm-kind.yml at the tag's commit with the release tag; the
`chart` job, the only one that can push to GHCR, needs it. A chart that cannot be
installed, upgraded or rolled back in a cluster therefore never reaches the registry.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
PUBLISH = REPO / ".github" / "workflows" / "publish-chart.yml"
KIND = REPO / ".github" / "workflows" / "helm-kind.yml"


def _jobs() -> dict[str, Any]:
    return yaml.safe_load(PUBLISH.read_text(encoding="utf-8"))["jobs"]


def test_the_kind_job_calls_the_kind_workflow_with_the_release_tag() -> None:
    kind = _jobs()["kind"]
    # A same-repository call runs helm-kind.yml from the tag's own commit.
    assert kind["uses"] == "./.github/workflows/helm-kind.yml"
    assert kind["with"] == {"release-tag": "${{ github.ref_name }}"}
    assert kind["needs"] == "ci-green"
    assert kind["if"] == "github.repository == 'MSKazemi/novafabric'"
    # Read-only: the gate never needs to write anything.
    assert kind["permissions"] == {"contents": "read"}


def test_the_push_job_needs_the_kind_job() -> None:
    jobs = _jobs()
    pushing = [
        name
        for name, job in jobs.items()
        if (job.get("permissions") or {}).get("packages") == "write"
    ]
    assert pushing == ["chart"]
    needs = jobs["chart"]["needs"]
    assert "kind" in needs and "ci-green" in needs


def test_the_called_workflow_accepts_the_input() -> None:
    doc = yaml.safe_load(KIND.read_text(encoding="utf-8"))
    on = doc.get("on", doc.get(True))
    assert "release-tag" in on["workflow_call"]["inputs"]
    # It asks for no more than the caller grants it.
    assert doc["permissions"] == {"contents": "read"}
