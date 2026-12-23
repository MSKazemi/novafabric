"""examples/mlflow-demo: the offline path, with a simulated MLflow.

Runs the real ``nova capture``, ``seal init``, ``verify`` and ``diff`` CLI. No
MLflow package, server or network is used.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load() -> ModuleType:
    path = REPO / "examples" / "mlflow-demo" / "run.py"
    spec = importlib.util.spec_from_file_location("mlflow_demo_run", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def demo() -> ModuleType:
    return _load()


@pytest.fixture(scope="module")
def report(demo: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    result: dict[str, Any] = demo.run(tmp_path_factory.mktemp("mlflow-demo") / "out")
    return result


def test_the_regression_is_captured_sealed_and_found(report: dict[str, Any]) -> None:
    assert report["mlflow"] == "simulated"
    assert all(v["sealed"] and v["valid"] for v in report["verify"].values())
    assert report["decision"] == {"baseline": "no-action", "regressed": "page-oncall"}
    assert report["diff"]["changed_tools"] == ["read_threshold"]
    assert report["link"] == {"dry_run": "dry_run", "write": "published"}
    assert "performance_study" in report["not_run"]


def test_an_outage_and_a_lost_response_leave_one_run_per_capsule(
    report: dict[str, Any],
) -> None:
    assert report["outage"] == {
        "publish_during": "run_unavailable",
        "capsule_valid_during": True,
        "publish_after": "published",
        "publish_again": "already_published",
    }
    assert report["lost_response"] == {"first": "write_failed", "retry": "already_published"}
    published = [
        tags["novafabric.sync.record_id"]
        for tags in report["mlflow_tags"].values()
        if "novafabric.sync.record_id" in tags
    ]
    assert len(published) == len(set(published)) == 2


def test_tampering_is_refused_or_reported(report: dict[str, Any]) -> None:
    assert report["tampered_capsule"] == {
        "verify": {"exit_code": 1, "sealed": True, "valid": False},
        "link_refused": True,
    }
    assert report["altered_tag"] == {
        "capsule_matches": True,
        "tag_state": "differs",
        "relink": "conflict",
    }


def test_imported_and_native_capsules_are_distinguishable(report: dict[str, Any]) -> None:
    assert report["origin"]["native"]["capture_level"] is None
    assert report["origin"]["imported"]["capture_level"] == "ingested-otlp"


def test_an_existing_output_directory_is_refused(demo: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(FileExistsError):
        demo.run(tmp_path)
    assert list(tmp_path.iterdir()) == []
