"""A configured PostgreSQL metadata store is not cleared by a local purge: say so.

No PostgreSQL server is used here: the purge never connects to one.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from retention.test_sweep_keeps_data import _PURGE, _setup

_APPLY = ["retention", "apply", "-r", "prod", "--yes", "--json"]
_STORE = "postgresql-metadata-store"


def _run(*args: str) -> object:
    return CliRunner().invoke(app, list(args))


def _date_manifest(capsule: Path) -> None:
    """Date capsule.yaml: an undated capsule counts as 0 days old and is kept."""
    with (capsule / "capsule.yaml").open("a", encoding="utf-8") as fh:
        fh.write("created_at: '2020-01-01T00:00:00+00:00'\n")


def test_a_purge_with_a_postgres_metadata_store_is_reported_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch, _PURGE)
    monkeypatch.setenv("NOVAFABRIC_METADATA_BACKEND", "postgres")

    res = _run(*_APPLY)

    assert res.exit_code == 4, res.output
    assert not capsule.exists()
    out = json.loads(res.stdout)
    assert out["not_erased"] == [_STORE]
    assert [r["not_erased"] for r in out["due"]] == [[_STORE]]
    assert "erasure is incomplete" in res.stderr
    assert _STORE in (tmp_path / "audit.jsonl").read_text()


def test_a_purge_with_the_default_store_is_not_marked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup(tmp_path, monkeypatch, _PURGE)
    monkeypatch.delenv("NOVAFABRIC_METADATA_BACKEND", raising=False)

    res = _run(*_APPLY)

    assert res.exit_code == 0, res.output
    out = json.loads(res.stdout)
    assert "not_erased" not in out
    assert "not_erased" not in out["due"][0]


def test_capsule_delete_with_a_postgres_metadata_store_is_reported_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch, _PURGE)
    monkeypatch.setenv("NOVAFABRIC_METADATA_BACKEND", "postgres")

    _date_manifest(capsule)

    res = _run("capsule", "delete", "cap-old", "-r", "prod", "--age-days", "400")

    assert res.exit_code == 4, res.output
    assert not capsule.exists()
    assert "erasure is incomplete" in res.output
    assert _STORE in (tmp_path / "audit.jsonl").read_text()


def test_capsule_delete_with_the_default_store_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch, _PURGE)
    monkeypatch.delenv("NOVAFABRIC_METADATA_BACKEND", raising=False)

    _date_manifest(capsule)

    res = _run("capsule", "delete", "cap-old", "-r", "prod", "--age-days", "400")

    assert res.exit_code == 0, res.output
    assert "incomplete" not in res.output
