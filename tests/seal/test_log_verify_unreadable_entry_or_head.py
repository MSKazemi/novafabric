"""An entry body or tree head that is not text is a finding, never an exception."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.backup.restore import _verify_seal_log
from novafabric.cli.seal_propose import seal_app
from novafabric.trust.novaseal.merkle import (
    ROOT_VERSION_V1,
    ROOT_VERSION_V2,
    MerkleError,
    MerkleLog,
)
from seal.test_log_verify_unreadable_leaf import _postgres, _verify
from seal.test_postgres_log_verify_earlier_heads import _conn
from seal.test_root_versions import _v2_capsule, _v2_sealer_log

NOT_TEXT = {"not_utf8": "CAST(x'ff00ff' AS TEXT)", "blob": "x'ff00ff'", "text_in_a_blob": "x'7b7d'"}
UPDATE = {
    "body": "UPDATE leaves SET entry_json = {} WHERE leaf_index = 2",
    "head": "UPDATE tree_heads SET root_hash = {} WHERE tree_size = 3",
    "newest": "UPDATE tree_heads SET root_hash = {} WHERE tree_size = 5",
}
FINDING = {
    "body": "entry 2 has an unreadable body: it is not text",
    "head": "the tree head of size 3 has an unreadable hash: it is not text",
    "newest": "the tree head of size 5 has an unreadable hash: it is not text",
}


def _damaged(path: Path, where: str, kind: str, *, version: int = ROOT_VERSION_V2) -> Path:
    log = MerkleLog(path, root_version=version)
    for i in range(5):
        log.append({"index": i, "run_id": f"run-{i}", "capsule_id": f"capsule-{i}"})
    log.close()
    raw = sqlite3.connect(path)
    raw.execute("DROP TRIGGER reject_leaf_update")
    raw.execute(UPDATE[where].format(NOT_TEXT[kind]))
    raw.commit()
    raw.close()
    return path


@pytest.mark.parametrize("version", [ROOT_VERSION_V1, ROOT_VERSION_V2])
@pytest.mark.parametrize("kind", sorted(NOT_TEXT))
@pytest.mark.parametrize("where", sorted(UPDATE))
def test_sqlite_reports_it_once(tmp_path: Path, where: str, kind: str, version: int) -> None:
    result = _verify(_damaged(tmp_path / "m.db", where, kind, version=version))
    assert not result.consistent
    assert result.errors == [FINDING[where]]
    assert result.leaf_count == 5
    assert len(result.root_hash) == 64, "the leaf hashes are intact, so the root is known"


def test_a_readable_head_that_is_wrong_is_still_a_root_mismatch(tmp_path: Path) -> None:
    path = _damaged(tmp_path / "m.db", "head", "blob")
    raw = sqlite3.connect(path)
    raw.execute("UPDATE tree_heads SET root_hash = 'forged' WHERE tree_size IN (2, 5)")
    raw.commit()
    raw.close()
    errors = _verify(path).errors
    assert FINDING["head"] in errors
    assert [e.split(":")[0] for e in errors if e != FINDING["head"]] == [
        "root mismatch at size 2", "root mismatch at size 5",
    ]


@pytest.mark.parametrize("where", sorted(UPDATE))
def test_postgres_reports_it_once(where: str) -> None:
    """Postgres refuses such text itself, so a driver could only hand over bytes."""
    conn: Any = _conn()
    if where == "body":
        conn.leaves[2] = (*conn.leaves[2][:2], b"\xff\x00\xff")
    else:
        conn.heads[3 if where == "head" else 5] = b"\xff\x00\xff"
    for full in (False, True):
        result = _postgres(conn).verify_consistency(full=full)
        assert not result.consistent
        assert result.errors == [FINDING[where]]
        assert len(result.root_hash) == 64


@pytest.mark.parametrize("kind", sorted(NOT_TEXT))
def test_other_readers_raise_the_documented_error_or_skip_it(tmp_path: Path, kind: str) -> None:
    log = MerkleLog(_damaged(tmp_path / "body.db", "body", kind))
    with pytest.raises(MerkleError, match="entry 2 has an unreadable body"):
        log.get_leaf(2)
    assert log.get_leaf(1) == {"index": 1, "run_id": "run-1", "capsule_id": "capsule-1"}
    assert log.has_entry_for_run_id("run-4") and not log.has_entry_for_run_id("run-2")
    assert log.verify_entry(2), "its leaf hash is intact"
    log.close()

    log = MerkleLog(_damaged(tmp_path / "head.db", "newest", kind))
    for call in (log.current_root, lambda: log.root_at_size(5), lambda: log.verify_entry(0)):
        with pytest.raises(MerkleError, match="unreadable hash"):
            call()
    assert log.root_at_size(4) == log.compute_root_at_size(4)
    log.close()


def test_an_entry_that_is_not_json_raises_the_documented_error(tmp_path: Path) -> None:
    path = _damaged(tmp_path / "m.db", "body", "blob")
    raw = sqlite3.connect(path)
    raw.execute("UPDATE leaves SET entry_json = '{' WHERE leaf_index = 2")
    raw.commit()
    raw.close()
    log = MerkleLog(path, read_only=True)
    with pytest.raises(MerkleError, match="entry 2 has an unreadable body: it is not JSON"):
        log.get_leaf(2)
    log.close()


@pytest.mark.parametrize("kind", ["not_utf8", "blob"])
@pytest.mark.parametrize("where", sorted(UPDATE))
def test_the_command_and_the_restore_check_report_it(
    tmp_path: Path, where: str, kind: str
) -> None:
    path = _damaged(tmp_path / "novaseal-merkle.db", where, kind)
    env = {"COLUMNS": "200", "NO_COLOR": "1"}
    result = CliRunner().invoke(seal_app, ["log", "verify", "--db", str(path)], env=env)
    assert result.exit_code == 1, result.output
    assert "Consistency: FAILED" in result.output
    assert FINDING[where] in result.output

    step = _verify_seal_log(tmp_path)
    assert not step.ok
    assert FINDING[where] in step.detail


@pytest.mark.parametrize("kind", ["not_utf8", "blob"])
def test_an_append_only_check_against_an_unreadable_head_is_no_traceback(
    tmp_path: Path, kind: str
) -> None:
    path = _damaged(tmp_path / "m.db", "head", kind)
    args = ["log", "verify", "--db", str(path), "--consistency", "3"]
    env = {"COLUMNS": "200", "NO_COLOR": "1"}
    result = CliRunner().invoke(seal_app, args, env=env)
    assert result.exit_code not in (0, None), result.output
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert "unreadable hash" in result.output


@pytest.mark.parametrize("kind", ["not_utf8", "blob"])
def test_a_capsule_is_not_verified_against_a_newest_head_it_cannot_read(
    tmp_path: Path, kind: str
) -> None:
    from novafabric.trust.novaseal import LOG_INCLUSION_FAILED, verify_seal_dir

    capsule = _v2_capsule(tmp_path)
    _v2_sealer_log(tmp_path / "s.db", 3).close()
    raw = sqlite3.connect(tmp_path / "s.db")
    raw.execute(f"UPDATE tree_heads SET root_hash = {NOT_TEXT[kind]}")  # noqa: S608
    raw.commit()
    raw.close()
    log = MerkleLog(tmp_path / "s.db", read_only=True)
    result = verify_seal_dir(capsule / ".seal", merkle_log=log)
    log.close()
    assert not result.valid
    assert result.log_inclusion == LOG_INCLUSION_FAILED, result.log_notes
