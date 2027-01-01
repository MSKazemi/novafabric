"""``integrations/airflow/live/matrix.py`` without Airflow: ``check.py`` is replaced.

It must never report a run as passed that did not pass, and never fill in a version
that was not recorded.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "airflow_live_matrix", REPO / "integrations" / "airflow" / "live" / "matrix.py"
)
assert _SPEC and _SPEC.loader
matrix = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(matrix)

PASSED = "PASS  a: b\nPASS: 31 checks, 0 failed, 10 s; everything is in /w\n"


def _versions() -> dict[str, Any]:
    environments: dict[str, dict[str, str]] = {}
    for _title, environment, name in matrix.COLUMNS:
        environments.setdefault(environment, {})[name] = f"v-{name}"
    return {"python": "3.12.0", "environments": environments}


def _runner(results: list[tuple[int, str, dict[str, Any] | None]]) -> Any:
    seen: list[list[str]] = []

    def run(command: list[str], log: Path) -> int:
        exit_code, output, versions = results[len(seen)]
        seen.append(command)
        work = Path(command[command.index("--work") + 1])
        if versions is not None:
            work.mkdir()
            (work / "versions.json").write_text(json.dumps(versions), encoding="utf-8")
        log.write_text(output, encoding="utf-8")
        return exit_code

    run.seen = seen  # type: ignore[attr-defined]
    return run


def test_each_interpreter_has_its_own_run_and_row(tmp_path: Path) -> None:
    run = _runner([(0, PASSED, _versions()), (0, PASSED, _versions())])
    rows = matrix.matrix(["py-a", "py-b"], tmp_path, nova_wheel="w.whl", runner=run)
    assert [row["passed"] for row in rows] == [True, True]
    assert [command[0] for command in run.seen] == ["py-a", "py-b"]
    assert len({command[command.index("--work") + 1] for command in run.seen}) == 2
    assert all(command[-2:] == ["--nova-wheel", "w.whl"] for command in run.seen)
    table = matrix.markdown(rows, "2000-01-02")
    assert table.count("31 of 31 passed | 2000-01-02 |") == 2
    assert "v-apache-airflow |" in table


@pytest.mark.parametrize(
    ("exit_code", "output", "with_versions", "says"),
    [
        (1, "FAIL: 31 checks, 2 failed, 9 s\n", True, "2 failed, 31 checks (exit 1)"),
        (1, "FAIL: set-up failed, no check was run\n", False, "no result (exit 1)"),
        (0, "no summary at all\n", True, "no result (exit 0)"),
        (1, PASSED, True, "not accepted (exit 1)"),
        (0, PASSED, False, "not accepted (exit 0)"),
        (0, "PASS: 0 checks, 0 failed\n", True, "not accepted (exit 0)"),
    ],
)
def test_anything_short_of_a_full_pass_is_not_a_pass(
    tmp_path: Path, exit_code: int, output: str, with_versions: bool, says: str
) -> None:
    run = _runner([(exit_code, output, _versions() if with_versions else None)])
    (row,) = matrix.matrix(["py"], tmp_path, runner=run)
    assert row["passed"] is False
    assert says in matrix.markdown([row], "2000-01-02")
    if not with_versions:
        assert set(row["versions"].values()) == {None}


def test_a_version_that_was_not_recorded_is_not_filled_in(tmp_path: Path) -> None:
    versions = _versions()
    del versions["environments"]["mlflow-venv"]
    (row,) = matrix.matrix(["py"], tmp_path, runner=_runner([(0, PASSED, versions)]))
    assert row["passed"] is False
    assert row["versions"]["MLflow"] is None
    assert "not recorded" in matrix.markdown([row], "2000-01-02")


def test_main_writes_both_files_and_exits_by_the_rows(tmp_path: Path) -> None:
    run = _runner([(0, PASSED, _versions()), (1, "boom\n", None)])
    work = tmp_path / "work"
    code = matrix.main(
        ["--python", sys.executable, "--python", sys.executable, "--work", str(work)],
        runner=run,
    )
    assert code == 1
    record = json.loads((work / "matrix.json").read_text(encoding="utf-8"))
    assert [row["passed"] for row in record["rows"]] == [True, False]
    assert (work / "matrix.md").read_text(encoding="utf-8").count("\n") == 4


def test_a_missing_interpreter_or_a_used_folder_stops_before_any_run(tmp_path: Path) -> None:
    run = _runner([])
    with pytest.raises(SystemExit):
        matrix.main(["--python", "no-such-python-xyz", "--work", str(tmp_path / "w")], runner=run)
    (tmp_path / "old").write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit):
        matrix.main(["--python", sys.executable, "--work", str(tmp_path)], runner=run)
    assert run.seen == []


def test_a_command_that_cannot_start_is_a_failed_run(tmp_path: Path) -> None:
    log = tmp_path / "log"
    assert matrix.run([str(tmp_path / "absent")], log) == 127
    assert "cannot start" in log.read_text(encoding="utf-8")
