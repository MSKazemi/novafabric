"""The chart runs one pod: one data volume, one SQLite registry, one writer."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "deploy" / "helm" / "novafabric"

helm_required = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def test_the_schema_allows_at_most_one_replica() -> None:
    schema = json.loads((CHART / "values.schema.json").read_text(encoding="utf-8"))
    replicas = schema["properties"]["replicaCount"]
    assert (replicas["minimum"], replicas["maximum"]) == (0, 1)


def test_no_shipped_values_file_asks_for_more() -> None:
    for path in CHART.glob("values*.yaml"):
        values = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert values.get("replicaCount", 1) <= 1, path.name


@helm_required
@pytest.mark.parametrize(("count", "renders"), [(0, True), (1, True), (2, False)])
def test_helm_refuses_a_second_replica(count: int, renders: bool) -> None:
    result = subprocess.run(
        ["helm", "template", "t", str(CHART),
         "--set", "postgres.auth.password=chart-test-only", "--set", f"replicaCount={count}"],
        capture_output=True, text=True, check=False, timeout=60,
    )  # fmt: skip
    assert (result.returncode == 0) is renders, result.stderr
    if not renders:
        assert "replicaCount" in result.stderr
