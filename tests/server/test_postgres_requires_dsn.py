"""The postgres backend without a DSN is refused, on every way of starting the server.

It used to start, report ``postgres``, and keep its data in a new SQLite
``registry.db``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app as cli_app
from novafabric.server import config as config_mod
from novafabric.server import factory
from novafabric.server.app import create_app
from novafabric.server.config import load_config
from novafabric.server.request_id import LOG_FORMAT_ENV

_DSN = "postgresql://nova@db.invalid:5432/nova"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    monkeypatch.setenv(LOG_FORMAT_ENV, "text")  # restored: `server start` writes it
    monkeypatch.setattr(config_mod, "_DEFAULT_CONFIG_PATH", tmp_path / "server.yaml")
    return tmp_path


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """What ``server start`` handed to uvicorn, instead of serving it."""
    import uvicorn

    calls: list[object] = []
    monkeypatch.setattr(uvicorn, "run", lambda target, **_kw: calls.append(target))
    return calls


@pytest.mark.parametrize("dsn", [None, "", "  "])
@pytest.mark.parametrize("extra", [[], ["--workers", "2"]])
def test_server_start_refuses_postgres_without_a_dsn(
    home: Path,
    served: list[object],
    monkeypatch: pytest.MonkeyPatch,
    dsn: str | None,
    extra: list[str],
) -> None:
    if dsn is not None:
        monkeypatch.setenv("NOVAFABRIC_POSTGRES_DSN", dsn)

    result = CliRunner().invoke(cli_app, ["server", "start", "--backend", "postgres", *extra])

    assert result.exit_code == 2, result.output
    assert "NOVAFABRIC_POSTGRES_DSN" in result.output
    assert served == []
    assert list(home.rglob("*.db")) == []


def test_app_refuses_postgres_without_a_dsn(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SERVER_BACKEND", "postgres")

    with pytest.raises(ValueError, match="NOVAFABRIC_POSTGRES_DSN"):
        with TestClient(create_app(load_config())):
            pass

    assert list(home.rglob("*.db")) == []


def test_worker_factory_refuses_postgres_without_a_dsn(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SERVER_BACKEND", "postgres")

    with pytest.raises(ValueError, match="NOVAFABRIC_POSTGRES_DSN"):
        factory.make_app()

    assert list(home.rglob("*.db")) == []


@pytest.mark.parametrize(
    ("backend", "dsn"), [("sqlite", None), ("postgres", _DSN)]
)
def test_server_start_still_serves_a_configured_backend(
    home: Path,
    served: list[object],
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
    dsn: str | None,
) -> None:
    if dsn is not None:
        monkeypatch.setenv("NOVAFABRIC_POSTGRES_DSN", dsn)

    result = CliRunner().invoke(cli_app, ["server", "start", "--backend", backend])

    assert result.exit_code == 0, result.output
    assert len(served) == 1
