"""``optional-integrations.yml`` runs every real-library test, and a skip fails it."""

from __future__ import annotations

import ast
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "optional-integrations.yml"
LIBRARIES = ("ray", "mlflow", "smolagents", "inspect_ai", "pydantic_ai")
#: Skips nowhere: the lock has the library, in an older major version.
OTHER_MAJOR = {"tests/replay/test_mcp_sdk_versions_e2e.py"}


def _doc() -> dict[Any, Any]:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(doc, dict)
    return doc


def _matrix() -> list[dict[str, str]]:
    return list(_doc()["jobs"]["real-library"]["strategy"]["matrix"]["include"])


def test_it_is_manual_and_weekly_only_and_read_only() -> None:
    doc = _doc()
    on = doc[True]  # PyYAML reads a bare `on:` as True
    assert set(on) == {"workflow_dispatch", "schedule"}
    assert doc["permissions"] == {"contents": "read"}
    assert "secrets." not in WORKFLOW.read_text(encoding="utf-8")


def test_every_file_that_needs_one_of_the_libraries_is_run() -> None:
    needing = {
        path.relative_to(REPO).as_posix()
        for path in (REPO / "tests").rglob("test_*.py")
        if path != Path(__file__).resolve()
        and any(
            f'importorskip("{lib}' in path.read_text(encoding="utf-8") for lib in LIBRARIES
        )
    }
    assert needing | OTHER_MAJOR == {path for row in _matrix() for path in row["path"].split()}


def test_the_ray_rows_install_the_release_the_ray_page_names() -> None:
    page = (REPO / "docs" / "integrations" / "ray-core.md").read_text(encoding="utf-8")
    (tested,) = re.findall(r"\*\*Tested with Ray (\d+\.\d+\.\d+)\*\*", page)
    packages = {row["suite"]: row["package"] for row in _matrix() if "ray" in row["suite"]}
    assert packages == {"ray": f"ray=={tested}", "ray-train": f"ray[train]=={tested}"}


def test_exactly_the_by_design_real_agent_skips_are_deselected() -> None:
    """A test that skips when ``sm.name == "real"`` would otherwise fail the job."""
    (row,) = [r for r in _matrix() if r["suite"] == "smolagents"]
    tree = ast.parse((REPO / row["path"]).read_text(encoding="utf-8"))
    by_design = {
        fn.name
        for fn in tree.body
        if isinstance(fn, ast.FunctionDef)
        for node in ast.walk(fn)
        if isinstance(node, ast.If)
        and ast.unparse(node.test) == "sm.name == 'real'"
        and "pytest.skip" in ast.unparse(node)
    }
    assert set(row["deselect"].split()) == by_design


@pytest.mark.parametrize(
    ("summary", "status", "passes"),
    [
        ("3 passed, 9 deselected in 1.0s", 0, True),
        ("2 passed, 1 skipped in 1.0s", 0, False),
        ("2 passed, 1 xfailed in 1.0s", 0, False),
        ("12 deselected in 1.0s", 5, False),  # pytest's status for "no test selected"
    ],
)
def test_the_run_step_fails_on_a_skip_or_an_empty_selection(
    tmp_path: Path, summary: str, status: int, passes: bool
) -> None:
    (step,) = [s for s in _doc()["jobs"]["real-library"]["steps"] if "SELECT" in s.get("env", {})]
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(
        f"#!/bin/sh\nprintf '%s\\n' \"$@\" > args\necho '{summary}'\nexit {status}\n"
    )
    python.chmod(0o755)
    env = {
        "PATH": os.environ["PATH"],
        "RUNNER_TEMP": str(tmp_path),
        "TEST_PATH": "tests/x.py tests/y.py",
        "SELECT": "real or live",
        "DESELECT": "",
    }
    done = subprocess.run(
        ["bash", "-c", step["run"]], cwd=tmp_path, env=env, capture_output=True, timeout=60
    )
    assert (done.returncode == 0) is passes
    # Each file is its own argument; the selection stays one.
    args = (tmp_path / "args").read_text().splitlines()
    assert args[-4:] == ["tests/x.py", "tests/y.py", "-k", "real or live"]
