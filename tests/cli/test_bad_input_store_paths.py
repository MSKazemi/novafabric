"""A capsule store that cannot be listed, and a NUL byte in a configured database path.

A store that is a file, or that this user may not read, was served and measured as an
empty one.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_UNUSABLE = ["a file", "no permission"]


def _no_listener(*args: object, **kwargs: object) -> None:
    raise AssertionError("the command started a server on bad input")


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    monkeypatch.setenv("COLUMNS", "500")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "nf").mkdir()
    # A regression must fail the test, not leave a listener running.
    try:
        import uvicorn
    except ImportError:
        return
    monkeypatch.setattr(uvicorn, "run", _no_listener)


@pytest.fixture(params=_UNUSABLE)
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Path]:
    """The default capsule store, made unusable."""
    path = tmp_path / "nf" / "capsules"
    if request.param == "a file":
        path.write_text("x")
        yield path
        return
    if os.geteuid() == 0:
        pytest.skip("root reads a directory whatever its mode")
    path.mkdir()
    path.chmod(0)
    yield path
    path.chmod(0o700)


def _refused(args: list[str], code: int, *words: str) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == code, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    for word in words:
        assert word in result.output


def test_server_start_refuses_a_store_it_cannot_list(store: Path) -> None:
    pytest.importorskip("uvicorn")
    _refused(["server", "start"], 2, "capsule directory", "cannot be listed")


def test_serve_refuses_a_store_it_cannot_list(store: Path) -> None:
    pytest.importorskip("uvicorn")
    pytest.importorskip("fastapi")
    # A file is named as `--capsule-dir` names it; a directory is found on opening.
    _refused(["serve", "--experimental", "--no-browser"], 2, "capsule directory", "cannot be")


@pytest.mark.parametrize("extra", [[], ["--apply"]], ids=["report", "apply"])
def test_usage_reconcile_does_not_measure_a_store_it_cannot_list(
    store: Path, extra: list[str]
) -> None:
    result = runner.invoke(app, ["server", "usage", "reconcile", *extra])
    assert result.exit_code == 1, result.output
    assert "cannot be listed" in result.output
    assert "derived" not in result.output


def test_usage_reconcile_still_measures_a_store_that_is_not_there_yet() -> None:
    result = runner.invoke(app, ["server", "usage", "reconcile"])
    assert result.exit_code == 0, result.output


def test_server_start_refuses_a_nul_byte_in_the_configured_database(tmp_path: Path) -> None:
    pytest.importorskip("uvicorn")
    config = tmp_path / "server.yaml"
    config.write_text('db_path: "/tmp/a\\0b"\n')
    _refused(["server", "start", "--config", str(config)], 2, "NUL byte")
