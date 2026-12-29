"""What integrations/airflow may touch, as ``ASSESSMENT.md`` records it.

Read from the source, without Airflow: the only Airflow import is the public Task SDK, so
no code can reach Airflow's metadata database, and nothing makes a network request.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
import urllib.error
from email.message import Message
from importlib import metadata
from pathlib import Path
from types import ModuleType

import pytest

PACKAGE = Path(__file__).resolve().parent.parent / "integrations" / "airflow"
SOURCE = PACKAGE / "src" / "novafabric_airflow"
ASSESSMENT = PACKAGE / "ASSESSMENT.md"
sys.path.insert(0, str(PACKAGE / "src"))

from novafabric_airflow import versions  # noqa: E402

#: Modules that open a database or a connection, or that hide what is imported.
FORBIDDEN = frozenset({
    "sqlalchemy", "sqlite3", "psycopg", "psycopg2", "asyncpg", "alembic",
    "socket", "ssl", "urllib", "http", "requests", "httpx", "aiohttp",
})
#: Attributes of the task instance that the operators read, or call.
TASK_INSTANCE = {
    "dag_id", "run_id", "task_id", "map_index", "try_number", "loop", "xcom_push", "xcom_pull",
}


def _imports(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names.add(node.module or "")
    return names


def _forbidden(source: str) -> set[str]:
    return {
        name for name in _imports(source)
        if name.split(".")[0] in FORBIDDEN
        or (name.split(".")[0] == "airflow" and name != "airflow.sdk")
    }


@pytest.mark.parametrize("path", sorted(SOURCE.rglob("*.py")), ids=lambda p: p.name)
def test_the_package_uses_only_the_public_task_sdk_and_opens_no_database(path: Path) -> None:
    assert _forbidden(path.read_text(encoding="utf-8")) == set()


@pytest.mark.parametrize(
    "line",
    [
        "from airflow.models import TaskInstance",
        "from airflow import settings",
        "import airflow.utils.session",
        "def f():\n    from airflow.providers.standard.operators.bash import BashOperator",
        "import sqlalchemy.orm",
        "from urllib import request",
    ],
)
def test_the_boundary_check_sees_a_crossing(line: str) -> None:
    assert _forbidden(line)


def test_the_assessment_names_every_airflow_and_nova_touch_point() -> None:
    text = ASSESSMENT.read_text(encoding="utf-8")
    source = "".join(p.read_text(encoding="utf-8") for p in SOURCE.rglob("*.py"))
    used = set(re.findall(r"\bti\.(\w+)", source))
    assert used == TASK_INSTANCE  # a new one must be recorded
    for name in sorted(used):
        assert f"`{name}`" in text, name
    commands = {
        " ".join(c for c in found if c)
        for found in re.findall(
            r'\[executable, "(capture|validate|verify|lineage)"(?:, "([a-z-]+)")?', source)
    }
    assert commands == {"capture --output-dir", "validate", "verify", "lineage emit-openlineage"}
    for command in ("capture", "validate", "verify", "lineage emit-openlineage"):
        assert f"`nova {command}" in text, command


def _live_check() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "airflow_live_check", PACKAGE / "live" / "check.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_live_check_reads_versions_from_the_environment_it_names() -> None:
    check = _live_check()
    found = check.installed_versions(sys.executable, ("pytest", "no-such-distribution"))
    assert found == {"pytest": metadata.version("pytest"), "no-such-distribution": None}


def test_the_live_check_records_every_component_of_the_version_matrix() -> None:
    recorded = {name for names in _live_check().VERSIONS.values() for name in names}
    assert {
        "apache-airflow", "apache-airflow-task-sdk", "apache-airflow-providers-standard",
        "apache-airflow-providers-openlineage", "novafabric-airflow", "novafabric", "mlflow",
    } == recorded


def _matrix() -> list[dict[str, str]]:
    """The rows of the README's table of verified versions."""
    section = (PACKAGE / "README.md").read_text(encoding="utf-8").split("### Verified versions")[1]
    lines = [line for line in section.split("\n## ")[0].splitlines() if line.startswith("|")]
    header, _, *rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in lines]
    return [dict(zip(header, row, strict=True)) for row in rows]


def test_the_version_matrix_names_every_component_of_a_tested_release() -> None:
    rows = _matrix()
    assert rows
    for row in rows:
        assert row["Airflow"] == versions.TESTED_AIRFLOW
        assert row["Task SDK"].startswith(f"{versions.SUPPORTED_TASK_SDK}.")
        for column in (
            "Python", "Standard provider", "OpenLineage provider", "NovaFabric", "MLflow",
        ):
            assert re.fullmatch(r"\d+\.\d+(\.\w+)*", row[column]), (column, row)
        assert re.fullmatch(r"\d+ of \d+ passed", row["Live check"]), row


@pytest.mark.parametrize("code, attempts", [(503, 3), (409, 1)])
def test_the_live_check_retries_only_a_request_that_airflow_says_to_retry(
    code: int, attempts: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Airflow on SQLite answers 503 to a write that found the database locked."""
    check = _live_check()
    monkeypatch.setattr(check.time, "sleep", lambda _seconds: None)
    sent: list[object] = []

    class Busy:
        def call(self, method: str, path: str, body: object) -> None:
            sent.append((method, path, body))
            if len(sent) < 3:
                raise urllib.error.HTTPError(path, code, "busy", Message(), None)

    if code == 503:
        check.post_while_busy(Busy(), "/api/v2/backfills", {"dag_id": "d"})
    else:
        with pytest.raises(urllib.error.HTTPError):
            check.post_while_busy(Busy(), "/api/v2/backfills", {"dag_id": "d"})
    assert sent == [("POST", "/api/v2/backfills", {"dag_id": "d"})] * attempts
