"""``nova capture`` checks its masker names and the asset registry before it writes."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.registry.service import register_asset
from novafabric.spec.validator import validate_spec

ASSET = "checked-tool@1.0.0"
SPEC = """\
novafabric_spec_version: "1"
asset_type: tool
name: checked-tool
version: 1.0.0
status: development
description: tool for the capture checks
spec:
  entrypoint: /run
"""


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "registry.db"))
    monkeypatch.chdir(tmp_path)


def _capture(tmp_path: Path, *options: str) -> tuple[int, str, bool]:
    """The exit code, the output on one line, and whether the workload ran."""
    mark = tmp_path / "ran"
    result = CliRunner().invoke(
        app,
        ["capture", "--no-daemon", *options, "--"]
        + [sys.executable, "-c", f"open({str(mark)!r}, 'w').close()"],
    )
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return result.exit_code, " ".join(result.output.split()), mark.exists()


def _damage(tmp_path: Path, how: str) -> None:
    registry = tmp_path / "registry.db"
    if how == "garbage":
        registry.write_text("not a database")
    elif how == "directory":
        registry.mkdir()
    else:  # the right first bytes, then nothing SQLite can read
        registry.write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)


@pytest.mark.parametrize("name", ["", "  "])
def test_an_empty_masker_name_is_refused(tmp_path: Path, name: str) -> None:
    code, output, ran = _capture(tmp_path, "--masker", name)
    assert (code, ran) == (2, False)
    assert "a masker name is empty" in output
    assert not (tmp_path / "nf" / "capsules").exists()


@pytest.mark.parametrize("how", ["garbage", "directory", "damaged pages"])
@pytest.mark.parametrize(
    "requirement", [["--require-asset-status", "production"], ["--require-registered"]]
)
def test_a_damaged_registry_refuses_a_requirement(
    tmp_path: Path, how: str, requirement: list[str]
) -> None:
    _damage(tmp_path, how)
    code, output, ran = _capture(tmp_path, "--asset", ASSET, *requirement)
    assert (code, ran) == (2, False)
    assert f"error: asset {ASSET} cannot be checked: the registry database" in output
    assert not (tmp_path / "nf" / "capsules").exists()


def test_a_damaged_registry_does_not_block_a_warning_only_check(tmp_path: Path) -> None:
    _damage(tmp_path, "garbage")
    code, output, ran = _capture(
        tmp_path, "--asset", ASSET, "--warn-if-asset-status", "development"
    )
    assert (code, ran) == (0, True)
    assert f"warning: the status of asset {ASSET} was not checked" in output


def _damage_the_row(tmp_path: Path, column: str) -> None:
    _register(tmp_path)
    connection = sqlite3.connect(tmp_path / "registry.db")
    connection.execute(f"UPDATE assets SET {column} = CAST(? AS TEXT)", (b"stored-text\xff",))
    connection.commit()
    connection.close()


@pytest.mark.parametrize("column", ["status", "spec_json"])
def test_an_asset_that_is_not_text_does_not_block_a_warning_only_check(
    tmp_path: Path, column: str
) -> None:
    _damage_the_row(tmp_path, column)
    code, output, ran = _capture(
        tmp_path, "--asset", ASSET, "--warn-if-asset-status", "development"
    )
    assert (code, ran) == (0, True), output
    assert (
        f"warning: the status of asset {ASSET} was not checked: "
        f"a stored asset cannot be read (the record is '{ASSET}')" in output
    )
    assert "stored-text" not in output


@pytest.mark.parametrize("column", ["status", "spec_json"])
@pytest.mark.parametrize(
    "requirement", [["--require-asset-status", "development"], ["--require-registered"]]
)
def test_an_asset_that_is_not_text_refuses_a_requirement(
    tmp_path: Path, requirement: list[str], column: str
) -> None:
    _damage_the_row(tmp_path, column)
    code, output, ran = _capture(tmp_path, "--asset", ASSET, *requirement)
    assert (code, ran) == (2, False), output
    assert f"error: asset {ASSET} cannot be checked: a stored asset cannot be read" in output
    assert "stored-text" not in output
    assert not (tmp_path / "nf" / "capsules").exists()


def test_an_unmet_requirement_writes_nothing(tmp_path: Path) -> None:
    _register(tmp_path)
    code, output, ran = _capture(
        tmp_path, "--asset", ASSET, "--require-asset-status", "production"
    )
    assert (code, ran) == (1, False)
    assert "not in the required set" in output
    assert not (tmp_path / "nf" / "capsules").exists()


def test_a_met_requirement_captures(tmp_path: Path) -> None:
    _register(tmp_path)
    code, output, ran = _capture(
        tmp_path, "--asset", ASSET, "--require-asset-status", "development"
    )
    assert (code, ran) == (0, True), output
    assert "NOT enforced" not in output


def test_an_unregistered_asset_is_named_and_said_not_to_be_enforced(tmp_path: Path) -> None:
    import logging

    records: list[str] = []

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    log, handler = logging.getLogger("novafabric.capture.orchestrator"), Keep()
    log.addHandler(handler)
    try:
        code, _, ran = _capture(
            tmp_path, "--asset", "ghost@v1", "--require-asset-status", "staging,production"
        )
        assert (code, ran) == (0, True)
        _capture(tmp_path, "--asset", "ghost@v1", "--warn-if-asset-status", "staging")
    finally:
        log.removeHandler(handler)
    first, second = [r for r in records if "ghost@v1" in r]
    assert "'ghost@v1' is not registered" in first
    assert "(staging, production) was NOT enforced" in first
    assert "enforced" not in second


def _register(tmp_path: Path) -> None:
    path = tmp_path / "tool.yaml"
    path.write_text(SPEC)
    register_asset(validate_spec(path), path, db_path=tmp_path / "registry.db")
