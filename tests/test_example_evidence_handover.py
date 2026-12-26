"""examples/evidence-handover: two of three synthetic runs, checked as the reviewer would.

Runs the real CLI. No network is involved.
"""

from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

# One xdist worker, so the module-scoped demo run happens once and not once per worker.
pytestmark = pytest.mark.xdist_group("example-evidence-handover")

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "evidence-handover"


@pytest.fixture(scope="module")
def demo() -> ModuleType:
    spec = importlib.util.spec_from_file_location("evidence_handover_run", EXAMPLE / "run.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def done(demo: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, Any]]:
    out = tmp_path_factory.mktemp("evidence-handover") / "out"
    return out, demo.run(out)


def test_the_reviewer_learns_what_was_left_out(
    demo: ModuleType, done: tuple[Path, dict[str, Any]]
) -> None:
    _, report = done
    received = report["reviews"]["received"]

    assert received["exit_code"] == 0 and received["valid"] is True
    assert received["selection"] == {
        "partial": True, "listed": 3, "held": 2, "left_out": 1,
        "left_out_run_ids": report["runs_in_scope"][2:],
        "export_statement": {
            "exported_by": "SYNTHETIC exporter",
            "authority": "SYNTHETIC review request 1",
            "basis": "stated by the exporter, not checked",
        },
    }  # fmt: skip
    assert demo.passed(report)


@pytest.mark.parametrize("name", ["altered", "another_key"])
def test_a_wrong_input_does_not_verify(
    done: tuple[Path, dict[str, Any]], name: str
) -> None:
    review = done[1]["reviews"][name]

    assert review["exit_code"] == 1 and review["valid"] is False


def test_the_reviewer_gets_no_content_of_the_run_left_out(
    done: tuple[Path, dict[str, Any]],
) -> None:
    with zipfile.ZipFile(done[0] / "reviewer" / "handover.zip") as bundle:
        everything = b"".join(bundle.read(n) for n in bundle.namelist())

    assert b"ticket 1" in everything and b"ticket 2" in everything
    assert b"ticket 3" not in everything
    assert [p.name for p in (done[0] / "exporter" / "keys").iterdir()] == ["ed25519.pub.pem"]


def test_an_existing_output_directory_is_refused(demo: ModuleType, tmp_path: Path) -> None:
    assert demo.main([str(tmp_path)]) == 2
    assert not list(tmp_path.iterdir())
