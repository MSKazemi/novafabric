"""A log entry that cannot be read may be the one asked for: no lookup answers "not there".

With its own entry damaged, a run whose seal was removed read as one that was never sealed.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from novafabric.assure.integrity import check_integrity
from novafabric.cli.main import app
from novafabric.forensics.source_check import check_sources
from novafabric.serve.seal_listing import SealListing
from novafabric.trust.novaseal.merkle import MerkleError, MerkleLog, PostgresMerkleLog
from novafabric.trust.novaseal.removed_seal import (
    LOG_NOT_READ,
    ConfiguredLog,
    removed_seal_finding_here,
    removed_seal_log_not_read,
    removed_seal_not_checked,
)

from .test_removed_seal_tampering import (  # noqa: F401 — home is a fixture
    OTHER,
    RUN,
    _capsule,
    _seal_into_log,
    home,
)

#: SQL expressions for a stored body that names no run: not text, not JSON, not an object.
UNREADABLE = {
    "not_utf8": "CAST(x'ff00ff' AS TEXT)",
    "blob": "CAST(entry_json AS BLOB)",
    "not_json": "substr(entry_json, 1, length(entry_json) - 1)",
    "empty": "''",
    "not_an_object": "'[' || entry_json || ']'",
    "nested_too_deep": f"'{'[' * 100_000}'",
}
ROWS: dict[str, Any] = {
    "not_text": b"\xff\x00\xff", "not_json": "not json", "not_an_object": "[]", "null": None,
}
KEYID = "ab" * 32


def _damage(home: Path, kind: str, run_id: str) -> None:  # noqa: F811
    raw = sqlite3.connect(home / "log.db")
    raw.execute("DROP TRIGGER reject_leaf_update")
    changed = raw.execute(
        f"UPDATE leaves SET entry_json = {UNREADABLE[kind]}"  # noqa: S608
        " WHERE json_extract(entry_json, '$.run_id') = ?",
        (run_id,),
    ).rowcount
    raw.commit()
    raw.close()
    assert changed == 1


@pytest.fixture(params=[False, True], ids=["only-entry", "beside-another-run"])
def removed(request: pytest.FixtureRequest, home: Path) -> Path:  # noqa: F811
    """A capsule whose seal was removed and whose log entry is about to be damaged."""
    if request.param:
        _seal_into_log(home, OTHER)
    _seal_into_log(home, RUN)
    return _capsule(home, RUN)


@pytest.mark.parametrize("kind", sorted(UNREADABLE))
def test_a_removed_seal_with_a_damaged_entry_is_not_never_sealed(
    removed: Path, home: Path, kind: str  # noqa: F811
) -> None:
    assert removed_seal_finding_here(removed) is not None
    _damage(home, kind, RUN)

    assert removed_seal_finding_here(removed) is None  # nothing shows which run it was
    assert removed_seal_log_not_read(removed)
    assert removed_seal_not_checked(removed) == LOG_NOT_READ
    shared = ConfiguredLog()
    assert removed_seal_finding_here(removed, shared) is None
    with pytest.raises(MerkleError, match="cannot be read"):
        shared.run_entries(RUN)


@pytest.mark.parametrize("kind", ["not_utf8", "not_json"])
def test_every_command_that_says_not_sealed_says_it_too(
    removed: Path, home: Path, kind: str  # noqa: F811
) -> None:
    _damage(home, kind, RUN)

    text = CliRunner().invoke(app, ["verify", str(removed)])
    assert text.exit_code == 1
    said = " ".join(text.output.split())
    assert LOG_NOT_READ in said
    assert "was not sealed with NovaSeal" not in said
    answer = json.loads(CliRunner().invoke(app, ["verify", str(removed), "--json"]).output)
    assert answer["removed_seal_not_checked"] == LOG_NOT_READ
    integrity = check_integrity(removed)
    assert (integrity.state, integrity.reasons) == ("unsealed", [LOG_NOT_READ])
    [source] = check_sources([removed.name], removed.parent)
    assert LOG_NOT_READ in (source.detail or "")


@pytest.mark.parametrize("kind", ["not_utf8", "not_json"])
def test_another_runs_damaged_entry_does_not_hide_the_finding(
    home: Path, kind: str  # noqa: F811
) -> None:
    _seal_into_log(home, OTHER)
    _seal_into_log(home, RUN)
    capsule = _capsule(home, RUN)
    _damage(home, kind, OTHER)

    for shared in (None, ConfiguredLog()):
        finding = removed_seal_finding_here(capsule, shared)
        assert finding is not None and RUN in finding
    [row] = SealListing().flag([{"capsule_path": str(capsule)}])
    assert row.get("seal_invalid")


@pytest.mark.parametrize("kind", ["not_utf8", "not_json"])
def test_a_damaged_manifest_beside_a_damaged_entry_is_not_checked(
    home: Path, kind: str  # noqa: F811
) -> None:
    _seal_into_log(home, RUN)
    capsule = _capsule(home, RUN)
    (capsule / "capsule.yaml").write_text("{")
    _damage(home, kind, RUN)
    assert removed_seal_not_checked(capsule) == LOG_NOT_READ


def _sqlite(tmp_path: Path, kind: str) -> MerkleLog:
    log = MerkleLog(tmp_path / "m.db")
    log.append({"run_id": "kept", "capsule_id": "c-kept", "keyid": KEYID})
    log.append({"run_id": "lost", "capsule_id": "c-lost", "keyid": "cd" * 32})
    log._conn.execute("DROP TRIGGER reject_leaf_update")
    log._conn.execute(
        f"UPDATE leaves SET entry_json = {UNREADABLE[kind]} WHERE leaf_index = 1"  # noqa: S608
    )
    log._conn.commit()
    return log


def _postgres(body: object) -> PostgresMerkleLog:
    kept = json.dumps(
        {"run_id": "kept", "capsule_id": "c-kept", "keyid": KEYID},
        sort_keys=True, separators=(",", ":"),
    )
    log = PostgresMerkleLog("postgresql://unused/unused")
    log._conn = MagicMock()
    cursor = log._conn.cursor.return_value.__enter__.return_value
    cursor.__iter__.side_effect = lambda: iter([(body,), (kept,)])
    cursor.fetchone.side_effect = lambda: (
        (1,) if KEYID in cursor.execute.call_args.args[1][0] else None
    )
    return log


def _lookups(log: MerkleLog | PostgresMerkleLog) -> None:
    assert log.has_entry_for_run_id("kept")
    assert log.has_entry_for_capsule_id("c-kept")
    assert log.has_entries_for_keyid(KEYID)
    assert [e["run_id"] for e in log.run_entries("kept")] == ["kept"]
    assert log.names_a_run()
    for absent in (
        lambda: log.has_entry_for_run_id("lost"),
        lambda: log.has_entry_for_capsule_id("c-lost"),
        lambda: log.has_entries_for_keyid("ef" * 32),
        lambda: log.run_entries("lost"),
    ):
        with pytest.raises(MerkleError, match="cannot be read"):
            absent()
    # Asking for nothing is answered without the log.
    assert not log.has_entry_for_run_id("") and log.run_entries("") == []
    assert not log.has_entries_for_keyid("%")


@pytest.mark.parametrize("kind", sorted(UNREADABLE))
def test_sqlite_lookups(tmp_path: Path, kind: str) -> None:
    log = _sqlite(tmp_path, kind)
    _lookups(log)
    log._conn.execute("DROP TRIGGER reject_leaf_delete")
    log._conn.execute("DELETE FROM leaves WHERE leaf_index = 0")
    with pytest.raises(MerkleError, match="cannot be read"):
        log.names_a_run()
    log.close()


@pytest.mark.parametrize("kind", sorted(ROWS))
def test_postgres_lookups(kind: str) -> None:
    _lookups(_postgres(ROWS[kind]))


def test_an_entry_of_an_earlier_release_names_no_run_and_is_readable(tmp_path: Path) -> None:
    log = MerkleLog(tmp_path / "m.db")
    log.append({"capsule_id": "c", "keyid": KEYID})
    assert not log.has_entry_for_run_id("lost")
    assert log.run_entries("lost") == [] and not log.names_a_run()
    assert not log.has_entries_for_keyid("ef" * 32)
    log.close()


@pytest.mark.parametrize("kind", ["not_utf8", "empty"])
def test_a_forged_seal_does_not_pass_as_one_from_another_log(tmp_path: Path, kind: str) -> None:
    """Whose log it is decides what absence means, so that question is not answered "no"."""
    from novafabric.trust.novaseal import _sealer_log_keyid

    log = _sqlite(tmp_path, kind)
    with pytest.raises(MerkleError, match="cannot be read"):
        _sealer_log_keyid(log, ("cd" * 32,))
    log.close()
