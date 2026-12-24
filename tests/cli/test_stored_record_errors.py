"""A stored record that cannot be read is a one-line error in the CLI, never a traceback.

The servers answer 422 for the same records. The message names the record, so that an operator
can find it, and never repeats what the record holds.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_STORED = "stored-text-that-must-not-show"

_SPEC = """\
novafabric_spec_version: "1"
asset_type: tool
name: damaged-asset
version: {version}
status: development
description: asset for the stored-record tests
spec:
  entrypoint: /run
"""


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A registry with version 2.0.0 of one asset in production, and version 1.0.0."""
    db = tmp_path / "registry.db"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.log"))
    for version in ("1.0.0", "2.0.0"):
        spec = tmp_path / f"{version}.yaml"
        spec.write_text(_SPEC.format(version=version))
        result = runner.invoke(app, ["register", str(spec)])
        assert result.exit_code == 0, result.output
    _set(db, "status", "production", "2.0.0")
    return db


def _set(db: Path, column: str, value: str | bytes, version: str) -> None:
    with sqlite3.connect(db) as conn:
        conn.execute(f"UPDATE assets SET {column} = CAST(? AS TEXT) WHERE version = ?", (value, version))
    conn.close()


def _rows(db: Path) -> list[Any]:
    conn = sqlite3.connect(db)
    conn.text_factory = bytes
    try:
        return conn.execute("SELECT version, status, spec_json FROM assets ORDER BY 1").fetchall()
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("column", "command", "message"),
    [
        ("status", ["promote", "direct", "damaged-asset@1.0.0", "--to", "staging"],
         "a stored asset cannot be read"),
        ("status", ["unregister", "damaged-asset@1.0.0", "--yes"],
         "a stored asset cannot be read"),
        ("status", ["unregister", "damaged-asset@1.0.0", "--yes", "--force"],
         "a stored asset cannot be read"),
        ("status", ["rollback", "damaged-asset", "--to", "1.0.0"],
         "a stored asset cannot be read"),
        ("spec_json", ["eval", "agent", "damaged-asset@1.0.0"],
         "a stored asset spec cannot be read"),
    ],
)
def test_a_damaged_asset_is_a_one_line_error(
    registry: Path,
    monkeypatch: pytest.MonkeyPatch,
    column: str,
    command: list[str],
    message: str,
) -> None:
    from novafabric.registry import service

    # The policy answers first, and allows no rollback to a version that was never in production.
    monkeypatch.setattr(service, "_require_direct_allow", lambda *_, **__: None)
    _set(registry, column, _STORED, "1.0.0")
    before = _rows(registry)

    result = runner.invoke(app, command)

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert f"error: {message} (the record is 'damaged-asset@1.0.0')\n" in result.stderr
    assert "Traceback" not in result.output
    assert _STORED not in result.output
    assert _rows(registry) == before


@pytest.mark.parametrize("stage", ["staging", "production"])
def test_a_status_that_is_not_text_is_the_same_error(
    registry: Path, stage: str
) -> None:
    """sqlite3 itself raises for it, before the status is looked at."""
    _set(registry, "status", _STORED.encode() + b"\xff", "1.0.0")
    before = _rows(registry)

    result = runner.invoke(app, ["promote", "direct", "damaged-asset@1.0.0", "--to", stage])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert (
        "error: a stored asset cannot be read (the record is 'damaged-asset@1.0.0')\n"
        in result.stderr
    )
    assert _STORED not in result.output
    assert _rows(registry) == before


def test_a_status_that_is_not_text_opens_no_proposal(registry: Path) -> None:
    from novafabric._stored_record import StoredRecordError
    from novafabric.registry.service import new_proposal_id, propose_promotion
    from novafabric.registry.signers import SignerTrustList
    from novafabric.spec.models import AssetStatus

    _set(registry, "status", b"\xff", "1.0.0")
    with pytest.raises(StoredRecordError, match="^a stored asset cannot be read"):
        propose_promotion(
            "damaged-asset", "1.0.0", AssetStatus.staging, "maker", "fp", "sig",
            db_path=registry, proposal_id=new_proposal_id(), trust_list=SignerTrustList("", {}),
        )


def test_a_hold_ledger_that_is_not_text_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    ledger = tmp_path / "home" / "registries" / "r" / "holds.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_bytes(b"\xff\n")

    result = runner.invoke(app, ["hold", "release", "hold-1"])

    assert result.exit_code == 1, result.output
    assert f"error: a hold ledger cannot be read (the ledger is {str(ledger)!r})\n" in result.stderr
    assert ledger.read_bytes() == b"\xff\n"


@pytest.mark.parametrize("stored", [_STORED.encode(), b"[]", _STORED.encode() + b"\xff"])
@pytest.mark.parametrize("extra", [[], ["--force"]])
def test_an_asset_whose_spec_cannot_be_read_is_not_promoted_but_can_be_removed(
    registry: Path, stored: bytes, extra: list[str]
) -> None:
    """Nobody can say what such a promotion approves. Removing it is how the registry is repaired."""
    _set(registry, "spec_json", stored, "1.0.0")
    before = _rows(registry)

    refused = runner.invoke(
        app,
        ["promote", "direct", "damaged-asset@1.0.0", "--to", "staging", *extra],
        input="damaged-asset\n",
    )

    assert refused.exit_code == 1, refused.output
    assert isinstance(refused.exception, SystemExit), repr(refused.exception)
    assert "cannot be read (the record is 'damaged-asset@1.0.0')\n" in refused.stderr
    assert _STORED not in refused.output
    assert _rows(registry) == before

    removed = runner.invoke(app, ["unregister", "damaged-asset@1.0.0", "--yes", *extra])

    assert removed.exit_code == 0, removed.output
    assert _STORED not in removed.output
    assert [version for version, *_ in _rows(registry)] == [b"2.0.0"]


@pytest.mark.parametrize(
    "command",
    [["eval", "agent", "damaged-asset@1.0.0"], ["inspect", "damaged-asset@1.0.0"], ["list"],
     ["diff", "damaged-asset@1.0.0", "damaged-asset@2.0.0"]],
)
@pytest.mark.parametrize("column", ["status", "spec_json"])
def test_reading_an_asset_that_is_not_text_never_shows_what_is_stored(
    registry: Path, column: str, command: list[str]
) -> None:
    _set(registry, column, _STORED.encode() + b"\xff", "1.0.0")

    result = runner.invoke(app, command)

    if command == ["list"] and result.exit_code == 0:  # it does not read every column
        assert _STORED not in result.output
        return
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert re.search(r"^error: a stored .* cannot be read \(.+\)$", result.stderr, re.M)
    assert _STORED not in result.output


def test_a_hold_reason_that_is_not_text_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    result = runner.invoke(app, ["hold", "create", "r", "--reason", "case \udcff"])
    assert result.exit_code == 1
    assert "the reason holds a character that is not valid Unicode" in result.output
    assert not list(tmp_path.rglob("holds.jsonl"))
