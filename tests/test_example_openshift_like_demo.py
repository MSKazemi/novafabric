"""examples/openshift-like-demo: a SIMULATED investigation, verified offline.

Runs the real CLI. No cluster and no network are involved.
"""

from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

# One xdist worker, so the module-scoped demo run happens once and not once per worker.
pytestmark = pytest.mark.xdist_group("example-openshift-like-demo")

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "openshift-like-demo"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("openshift_like_demo_run", EXAMPLE / "run.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def demo() -> ModuleType:
    return _load()


@pytest.fixture(scope="module")
def report(demo: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    result: dict[str, Any] = demo.run(tmp_path_factory.mktemp("openshift-like") / "out")
    return result


def test_the_genuine_bundle_verifies_and_both_altered_ones_do_not(
    demo: ModuleType, report: dict[str, Any]
) -> None:
    codes = {name: entry["exit_code"] for name, entry in report["bundles"].items()}

    assert codes == {"genuine": 0, "tampered": 1, "resigned": 1}
    assert demo.passed(report)


def test_an_independent_verify_needs_only_the_bundle_and_the_key(
    report: dict[str, Any],
) -> None:
    def verify(name: str) -> int:
        bundle = report["bundles"][name]["file"]
        key = report["trusted_public_key"]
        return CliRunner().invoke(app, ["verify", "--public-key", key, bundle]).exit_code

    assert verify("genuine") == 0
    assert verify("tampered") == 1


def test_the_one_tool_call_is_recorded_and_bound_to_the_simulated_audit_id(
    report: dict[str, Any],
) -> None:
    with zipfile.ZipFile(report["bundles"]["genuine"]["file"]) as bundle:
        (line,) = bundle.read("run-capsule/tool-calls.jsonl").splitlines()
    record = json.loads(line)

    assert record["tool_name"] == "pods_list"
    assert record["mcp"]["server_name"] == "simulated-openshift-like-cluster"
    assert "SIMULATED" in json.dumps(record["result"])
    (call,) = report["audit"]["calls"]
    assert call["audit_ids"] == ["5a1ab1e0-0000-4000-8000-000000000001"]
    assert call["authorization"] == "allowed"
    assert report["audit"]["statement_with_altered_log"] == "INVALID"


def test_the_report_and_every_fixture_say_simulated(report: dict[str, Any]) -> None:
    assert report["label"] == "SIMULATED"
    assert any("no real OpenShift" in item for item in report["not_covered"])
    for path in [EXAMPLE / "README.md", *(EXAMPLE / "fixtures").iterdir()]:
        assert "SIMULATED" in path.read_text(encoding="utf-8"), path.name


def test_an_existing_output_directory_is_refused(demo: ModuleType, tmp_path: Path) -> None:
    assert demo.main([str(tmp_path)]) == 2
    assert not list(tmp_path.iterdir())
