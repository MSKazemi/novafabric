"""A stored record that cannot be read is a one-line error in the CLI, never a traceback.

The servers answer 422 for the same records. The message names the record, so that an operator
can find it, and never repeats what the record holds.
"""

from __future__ import annotations

import hashlib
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
     ["diff", "damaged-asset@1.0.0", "damaged-asset@2.0.0"],
     ["asset", "diff", "damaged-asset@2.0.0", "damaged-asset@1.0.0"]],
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
    # Both diffs keep 1 for "the specs differ".
    assert result.exit_code == (2 if "diff" in command else 1), result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert re.search(r"^error: a stored .* cannot be read \(.+\)$", result.stderr, re.M)
    assert _STORED not in result.output


@pytest.mark.parametrize("command", [["diff"], ["asset", "diff"]])
@pytest.mark.parametrize("stored", ["[]", "{" + _STORED, "[" * 100_000])
def test_a_spec_that_is_no_json_object_is_not_compared(
    registry: Path, command: list[str], stored: str
) -> None:
    _set(registry, "spec_json", stored, "1.0.0")

    result = runner.invoke(app, [*command, "damaged-asset@1.0.0", "damaged-asset@2.0.0"])

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert (
        "error: a stored asset spec cannot be read (the record is 'damaged-asset@1.0.0')\n"
        in result.stderr
    )
    assert _STORED not in result.output


@pytest.mark.parametrize("stored", [_STORED.encode(), b"[]", _STORED.encode() + b"\xff"])
@pytest.mark.parametrize("status", ["development", "staging", "production"])
def test_an_asset_whose_spec_cannot_be_read_can_be_archived(
    registry: Path, stored: bytes, status: str
) -> None:
    """Archiving approves nothing, and is the only step out of production."""
    _set(registry, "status", status, "1.0.0")
    _set(registry, "spec_json", stored, "1.0.0")

    result = runner.invoke(
        app, ["promote", "direct", "damaged-asset@1.0.0", "--to", "archived"]
    )

    assert result.exit_code == 0, result.output
    assert _STORED not in result.output
    assert _rows(registry)[0] == (b"1.0.0", b"archived", stored)
    with sqlite3.connect(registry) as conn:
        entry = conn.execute(
            "SELECT version, from_status, to_status, spec_sha256 FROM asset_status_history "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
    conn.close()
    assert entry == ("1.0.0", status, "archived", hashlib.sha256(stored).hexdigest())


@pytest.mark.parametrize("stored", [_STORED.encode(), b"production\xff"])
def test_an_asset_whose_status_cannot_be_read_is_not_archived(
    registry: Path, stored: bytes
) -> None:
    _set(registry, "status", stored, "1.0.0")
    before = _rows(registry)

    result = runner.invoke(
        app, ["promote", "direct", "damaged-asset@1.0.0", "--to", "archived"]
    )

    assert result.exit_code == 1, result.output
    assert "error: a stored asset cannot be read (the record is" in result.stderr
    assert _rows(registry) == before


@pytest.fixture
def released(registry: Path, tmp_path: Path) -> Path:
    """1.0.0, 2.0.0 and 3.0.0 were in production in that order; 3.0.0 is, and 4.0.0 never was."""
    from novafabric.registry.service import promote_asset
    from novafabric.spec.models import AssetStatus

    for version in ("3.0.0", "4.0.0"):
        spec = tmp_path / f"{version}.yaml"
        spec.write_text(_SPEC.format(version=version))
        assert runner.invoke(app, ["register", str(spec)]).exit_code == 0
    _set(registry, "status", "development", "2.0.0")
    for version in ("1.0.0", "2.0.0", "3.0.0"):
        promote_asset("damaged-asset", version, AssetStatus.production, "ops", db_path=registry)
    for version in ("1.0.0", "2.0.0"):
        _set(registry, "status", "archived", version)
    return registry


def _statuses(db: Path) -> list[bytes]:
    return [status for _, status, _ in _rows(db)]


@pytest.mark.parametrize("damaged", ["1.0.0", "3.0.0", "4.0.0"])
def test_a_damaged_version_does_not_block_a_rollback_to_a_healthy_one(
    released: Path, damaged: str
) -> None:
    """An old one, the one that is withdrawn, and one that was never in production."""
    _set(released, "spec_json", _STORED.encode() + b"\xff", damaged)

    result = runner.invoke(app, ["rollback", "damaged-asset", "--to", "2.0.0"])

    assert result.exit_code == 0, result.output
    assert _STORED not in result.output
    assert _statuses(released) == [b"archived", b"production", b"archived", b"development"]


def test_a_rollback_withdraws_the_newest_of_two_in_production_when_it_is_the_damaged_one(
    released: Path,
) -> None:
    """Promoting does not archive the version before, so there can be two."""
    _set(released, "status", "production", "2.0.0")
    _set(released, "spec_json", b"\xff", "3.0.0")

    result = runner.invoke(app, ["rollback", "damaged-asset", "--to", "1.0.0"])

    assert result.exit_code == 0, result.output
    assert _statuses(released) == [b"production", b"production", b"archived", b"development"]


@pytest.mark.parametrize("extra", [[], ["--to", "2.0.0"]])
def test_a_rollback_never_restores_or_silently_passes_over_a_damaged_version(
    released: Path, extra: list[str]
) -> None:
    from novafabric.registry.service import rollback_asset

    # A rollback and its undo: the history now says how both versions left production.
    rollback_asset("damaged-asset", "2.0.0", "ops", db_path=released)
    rollback_asset("damaged-asset", "3.0.0", "ops", db_path=released)
    _set(released, "spec_json", b"\xff", "2.0.0")
    before = _rows(released)

    result = runner.invoke(app, ["rollback", "damaged-asset", *extra])

    assert result.exit_code == 1, result.output
    assert (
        "error: a stored asset cannot be read (the record is 'damaged-asset@2.0.0')\n"
        in result.stderr
    )
    assert _rows(released) == before


#: No command can name such a registration, so the refusal says what can be done.
_REPAIR = (
    "no command can repair its name or version: restore the registry from a backup set "
    "with 'nova restore', or correct the row in the registry database"
)


@pytest.mark.parametrize("extra", [[], ["--to", "1.0.0"]])
@pytest.mark.parametrize("damaged", ["2.0.0", "3.0.0", "4.0.0"])
def test_a_rollback_refuses_beside_a_version_text_that_cannot_be_read(
    released: Path, damaged: str, extra: list[str]
) -> None:
    """It may be the version in production, or the one to come back to."""
    _set(released, "status", "production", "2.0.0")
    _set(released, "version", damaged.encode() + b"\xff", damaged)
    before = _rows(released)

    result = runner.invoke(app, ["rollback", "damaged-asset", *extra])

    assert result.exit_code == 1, result.output
    # The status history still knows the version; 4.0.0 has none.
    record = "damaged-asset" if damaged == "4.0.0" else f"damaged-asset@{damaged}"
    assert (
        f"error: a stored asset cannot be read (the record is '{record}'; {_REPAIR})\n"
        in result.stderr
    )
    assert _rows(released) == before


@pytest.mark.parametrize(("column", "value"), [("version", "9.9.9"), ("name", b"damaged-asset\xff")])
def test_a_rollback_refuses_when_a_registration_is_not_what_its_history_names(
    released: Path, column: str, value: str | bytes
) -> None:
    _set(released, "status", "production", "2.0.0")
    _set(released, column, value, "3.0.0")
    before = _rows(released)

    result = runner.invoke(app, ["rollback", "damaged-asset", "--to", "1.0.0"])

    assert result.exit_code == 1, result.output
    assert f"(the record is 'damaged-asset@3.0.0'; {_REPAIR})\n" in result.stderr
    assert _rows(released) == before


@pytest.mark.parametrize("extra", [[], ["--to", "1.0.0"]])
@pytest.mark.parametrize("stored", [_STORED.encode(), b"production\xff"])
@pytest.mark.parametrize("spec", [None, '{"edited": true}'])
def test_a_rollback_refuses_when_the_newest_production_version_has_an_unknown_status(
    released: Path, stored: bytes, extra: list[str], spec: str | None
) -> None:
    """It may be in production, and then it is the one to withdraw, not 2.0.0."""
    _set(released, "status", "production", "2.0.0")
    _set(released, "status", stored, "3.0.0")
    if spec is not None:
        _set(released, "spec_json", spec, "3.0.0")
    before = _rows(released)

    result = runner.invoke(app, ["rollback", "damaged-asset", *extra])

    assert result.exit_code == 1, result.output
    assert (
        "error: a stored asset cannot be read (the record is 'damaged-asset@3.0.0')\n"
        in result.stderr
    )
    assert _STORED not in result.output
    assert _rows(released) == before


def test_an_unknown_status_of_an_older_version_does_not_block_a_rollback(
    released: Path,
) -> None:
    """3.0.0 entered production after it, so 3.0.0 is the one to withdraw either way."""
    _set(released, "status", _STORED, "1.0.0")

    result = runner.invoke(app, ["rollback", "damaged-asset", "--to", "2.0.0"])

    assert result.exit_code == 0, result.output
    assert _statuses(released)[1:] == [b"production", b"archived", b"development"]


def test_a_rollback_passes_over_a_version_that_was_unregistered(released: Path) -> None:
    from novafabric.registry.service import unregister_asset

    unregister_asset("damaged-asset", "2.0.0", "ops", db_path=released)

    result = runner.invoke(app, ["rollback", "damaged-asset", "--to", "1.0.0"])

    assert result.exit_code == 0, result.output
    assert _statuses(released) == [b"production", b"archived", b"development"]


@pytest.mark.parametrize(
    ("column", "what"), [("status", "a stored asset"), ("spec_json", "a stored asset spec")]
)
def test_a_rollback_to_a_former_production_version_reads_its_status_and_spec(
    released: Path, column: str, what: str
) -> None:
    _set(released, column, _STORED, "2.0.0")
    if column == "spec_json":  # it was in production with this very text
        with sqlite3.connect(released) as conn:
            conn.execute(
                "INSERT INTO asset_status_history (asset_name, version, from_status, to_status, "
                "changed_at, changed_by, via, asset_id, spec_sha256) SELECT name, version, "
                "'staging', 'production', '2020-01-01T00:00:00+00:00', 'ops', 'promote', id, ? "
                "FROM assets WHERE version = '2.0.0'",
                (hashlib.sha256(_STORED.encode()).hexdigest(),),
            )
        conn.close()
    before = _rows(released)

    result = runner.invoke(app, ["rollback", "damaged-asset", "--to", "2.0.0"])

    assert result.exit_code == 1, result.output
    assert f"error: {what} cannot be read (the record is 'damaged-asset@2.0.0')\n" in result.stderr
    assert _STORED not in result.output
    assert _rows(released) == before


def test_a_spec_that_changes_after_the_gates_is_not_promoted(
    registry: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.registry import service
    from novafabric.spec.models import AssetStatus

    gates = service._check_promote_gates

    def then_edited(*args: Any, **kwargs: Any) -> bool:
        overridden = gates(*args, **kwargs)
        _set(registry, "spec_json", '{"edited": true}', "1.0.0")
        return overridden

    monkeypatch.setattr(service, "_check_promote_gates", then_edited)
    with pytest.raises(service.InvalidLifecycleTransitionError, match="nothing was written"):
        service.promote_asset(
            "damaged-asset", "1.0.0", AssetStatus.staging, "ops", db_path=registry
        )
    assert _rows(registry)[0][1] == b"development"


def test_an_asset_type_that_cannot_be_read_is_not_put_to_the_policy(registry: Path) -> None:
    """A policy that refuses by type would not know it."""
    _set(registry, "asset_type", b"tool\xff", "1.0.0")
    before = _rows(registry)

    result = runner.invoke(
        app, ["promote", "direct", "damaged-asset@1.0.0", "--to", "archived"]
    )

    assert result.exit_code == 1, result.output
    assert "(the record is 'damaged-asset@1.0.0')\n" in result.stderr
    assert _rows(registry) == before


@pytest.mark.parametrize("column", ["spec_json", "version"])
def test_a_damaged_older_version_does_not_hide_the_newest_one(
    registry: Path, column: str
) -> None:
    from novafabric.registry.service import latest_selector_note

    _set(registry, column, _STORED.encode() + b"\xff", "1.0.0")

    result = runner.invoke(app, ["inspect", "damaged-asset@latest"])

    assert result.exit_code == 0, result.output
    note = latest_selector_note("damaged-asset", "latest", "2.0.0", db_path=registry)
    if column == "spec_json":  # the highest version is found without the older specs
        assert note is None
    else:  # the damaged one may be the highest
        assert note is not None and "the 'latest' label is not known" in note
    assert _STORED not in f"{note}{result.output}"


def test_a_hold_reason_that_is_not_text_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    result = runner.invoke(app, ["hold", "create", "r", "--reason", "case \udcff"])
    assert result.exit_code == 1
    assert "the reason holds a character that is not valid Unicode" in result.output
    assert not list(tmp_path.rglob("holds.jsonl"))
