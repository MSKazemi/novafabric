"""Which Airflow the operators support: stated once, and checked when they load."""

from __future__ import annotations

import importlib
import logging
import re
import sys
import tomllib
from collections.abc import Iterator
from importlib import metadata
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "integrations" / "airflow"
sys.path.insert(0, str(PACKAGE / "src"))

import novafabric_airflow  # noqa: E402
from novafabric_airflow import versions  # noqa: E402

OPERATORS = "novafabric_airflow.operators"


def _forget_operators() -> None:
    sys.modules.pop(OPERATORS, None)
    vars(novafabric_airflow).pop("operators", None)


@pytest.fixture(autouse=True)
def _task_sdk(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A stand-in for the Task SDK: every version of it has ``BaseOperator``."""
    sdk = ModuleType("airflow.sdk")
    sdk.BaseOperator = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "airflow", ModuleType("airflow"))
    monkeypatch.setitem(sys.modules, "airflow.sdk", sdk)
    _forget_operators()
    yield
    _forget_operators()


def _install(monkeypatch: pytest.MonkeyPatch, version: str | None) -> None:
    def installed(name: str) -> str:
        assert name == "apache-airflow-task-sdk"
        if version is None:
            raise metadata.PackageNotFoundError(name)
        return version

    monkeypatch.setattr(versions.metadata, "version", installed)


@pytest.mark.parametrize("version", ["1.0.0", "1.3.2", "0.9"])
def test_an_older_airflow_is_refused_and_named(
    monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    _install(monkeypatch, version)
    with pytest.raises(ImportError, match=re.escape(f"Task SDK {version}")) as raised:
        novafabric_airflow.NovaCaptureOperator  # noqa: B018
    assert "support Airflow 3.4 (Task SDK 1.4)" in str(raised.value)
    # Also for a DAG that imports the module itself, and again on the next parse.
    for _ in range(2):
        with pytest.raises(versions.UnsupportedAirflowError):
            importlib.import_module(OPERATORS)


@pytest.mark.parametrize("version", ["1.4.0", "1.4.1", "1.4.12rc1"])
def test_the_supported_airflow_loads_silently(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, version: str
) -> None:
    _install(monkeypatch, version)
    with caplog.at_level(logging.INFO):
        assert novafabric_airflow.NovaCaptureOperator.__name__ == "NovaCaptureOperator"
    assert caplog.records == []


@pytest.mark.parametrize("version", ["1.5.0", "1.10.0", "2.0.0", "odd", None])
def test_a_newer_or_unknown_airflow_loads_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, version: str | None
) -> None:
    _install(monkeypatch, version)
    assert novafabric_airflow.NovaVerifyOperator.__name__ == "NovaVerifyOperator"
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert "tested on Airflow 3.4 only" in record.getMessage()
    assert (version or "of unknown version") in record.getMessage()


@pytest.mark.parametrize("broken", [None, "", KeyError("Version")])
def test_a_task_sdk_with_broken_metadata_loads_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, broken: Any
) -> None:
    """A ``dist-info`` without a version: ``importlib.metadata`` returns None for it."""
    def installed(_name: str) -> Any:
        if isinstance(broken, Exception):
            raise broken
        return broken

    monkeypatch.setattr(versions.metadata, "version", installed)
    assert novafabric_airflow.NovaCaptureOperator.__name__ == "NovaCaptureOperator"
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert "Task SDK of unknown version" in record.getMessage()


def test_the_live_workflow_runs_when_a_file_that_the_check_reads_changes() -> None:
    """All but NovaFabric itself, which the check builds from the whole checkout."""
    workflow = yaml.safe_load(
        (REPO / ".github" / "workflows" / "airflow-live.yml").read_text(encoding="utf-8"))
    patterns = workflow[True]["pull_request"]["paths"]  # YAML 1.1 reads the key `on` as true
    source = (PACKAGE / "live" / "check.py").read_text(encoding="utf-8")
    read = {"/".join(re.findall(r'"([^"]+)"', parts))
            for parts in re.findall(r'REPO((?: / "[^"]+")+)', source)}
    assert {"examples/airflow-dag", "integrations/mlflow/live/nova_side.py"} <= read
    for path in read:
        assert (REPO / path).exists(), path
        assert any(
            path == pattern or f"{path}/".startswith(pattern.removesuffix("**"))
            for pattern in patterns if pattern == path or pattern.endswith("/**")
        ), path


def test_every_place_names_the_same_versions() -> None:
    airflow, sdk, tested = (
        versions.SUPPORTED_AIRFLOW, versions.SUPPORTED_TASK_SDK, versions.TESTED_AIRFLOW,
    )
    assert tested.startswith(f"{airflow}.")
    project = tomllib.loads((PACKAGE / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["dependencies"] == [f"apache-airflow-task-sdk>={sdk}.0"]
    readme = (PACKAGE / "README.md").read_text(encoding="utf-8")
    assert f"| {airflow}.x (Task SDK {sdk}.x) | supported" in readme
    assert set(re.findall(r"Airflow (\d+\.\d+\.\d+)", readme)) == {tested}
    index = (REPO / "docs" / "integrations" / "README.md").read_text(encoding="utf-8")
    assert f"Supports Airflow {airflow}, run on {tested}" in " ".join(index.split())
    # The live check takes its version from the package.
    assert not re.search(r"\d+\.\d+\.\d+", _airflow_lines("live/check.py"))


def _airflow_lines(name: str) -> str:
    text = (PACKAGE / name).read_text(encoding="utf-8")
    return "\n".join(line for line in text.splitlines() if "AIRFLOW_VERSION" in line)
