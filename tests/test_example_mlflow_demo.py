"""examples/mlflow-demo: the offline path, with a simulated MLflow.

Runs the real ``nova capture``, ``seal init``, ``verify`` and ``diff`` CLI. No
MLflow package, server or network is used.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

# One xdist worker, so the module-scoped demo run happens once and not once per worker.
pytestmark = pytest.mark.xdist_group("example-mlflow-demo")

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


def test_the_demo_says_when_a_step_is_not_as_expected(
    demo: ModuleType, report: dict[str, Any]
) -> None:
    assert demo.unexpected(report) == []
    assert min(report["seconds"].values()) >= 0
    assert "installed_wheel" not in report["not_run"]
    altered = {**report, "link": {"dry_run": "dry_run", "write": "conflict"}}
    (line,) = demo.unexpected(altered)
    assert line.startswith("link: ")


def test_the_wheel_check_runs_every_command_of_the_readme(monkeypatch: pytest.MonkeyPatch) -> None:
    live = REPO / "integrations" / "mlflow" / "live"
    monkeypatch.syspath_prepend(str(live))
    monkeypatch.delitem(sys.modules, "check", raising=False)  # a name others may use
    spec = importlib.util.spec_from_file_location("demo_from_wheel", live / "demo_from_wheel.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sys.modules.pop("check", None)
    readme = (REPO / "examples" / "mlflow-demo" / "README.md").read_text(encoding="utf-8")
    commands = module.readme_commands(readme)
    assert [code for _, code in commands] == [0, 0, 0, 0, 0, 1]
    assert commands[2][0].endswith("examples/mlflow-demo/run.py ~/nova-mlflow-demo/out")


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


def test_an_existing_output_directory_is_refused(
    demo: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert demo.main([str(tmp_path)]) == 2
    assert "exists already" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_the_compose_setup_runs_the_demo_with_no_network() -> None:
    """Read from the files only: building the image needs Docker and downloads."""
    import yaml

    folder = REPO / "examples" / "mlflow-demo"
    service = yaml.safe_load((folder / "compose.yaml").read_text("utf-8"))["services"]["demo"]
    assert service["network_mode"] == "none"
    assert service["build"] == {"context": "../..", "dockerfile": "examples/mlflow-demo/Dockerfile"}

    dockerfile = (folder / "Dockerfile").read_text("utf-8")
    product = (REPO / "deploy" / "docker" / "Dockerfile").read_text("utf-8")
    images = [line.split()[1] for line in dockerfile.splitlines() if line.startswith("FROM ")]
    # The same pinned base images as the product image, so one bump covers both.
    assert images and all(f"FROM {image}" in product for image in images)
    assert "USER demo" in dockerfile
    # Every file the image copies from the example exists, and every module of it is copied.
    copied = {
        word for word in dockerfile.split()
        if word.startswith("examples/mlflow-demo/") and word.endswith(".py")
    }
    assert {Path(word).name for word in copied} == {p.name for p in folder.glob("*.py")}
