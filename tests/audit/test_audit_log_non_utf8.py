"""A byte that is not UTF-8 is a chain error on its line, never a traceback.

``AuditLog.verify`` and ``AuditLog.select`` read the log in text mode, so one
undecodable byte anywhere (disk damage, a hand edit) raised UnicodeDecodeError:
``verify`` checked nothing and ``select`` (which ``nova promote`` uses to vouch
for a seal bypass) raised instead of skipping the line, contrary to its docstring.
"""

from __future__ import annotations

import json
from pathlib import Path

from novafabric.audit import AuditEventType, AuditLog

BAD_LINE = b"\xff\xfe not utf-8 \xc3\x28\n"


def _seed(path: Path) -> AuditLog:
    log = AuditLog(path)
    log.append(AuditEventType.SEAL_BYPASS_CREATE, "alice", "cap-1", {"bypass_uuid": "u1"})
    log.append(AuditEventType.PROMOTE, "bob", "asset-a", {"note": "café ✓"})
    return log


def _insert_after_first_line(path: Path, data: bytes) -> None:
    first, rest = path.read_bytes().split(b"\n", 1)
    path.write_bytes(first + b"\n" + data + rest)


def test_verify_reports_a_non_utf8_line_instead_of_raising(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = _seed(path)
    _insert_after_first_line(path, BAD_LINE)

    errors = log.verify()

    assert any(e.startswith("line 2: not valid UTF-8") for e in errors), errors
    # The walk went on: line 3 still chains onto line 1, so the only error is line 2.
    assert len(errors) == 1, errors


def test_verify_still_flags_tampering_after_a_non_utf8_line(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = _seed(path)
    _insert_after_first_line(path, BAD_LINE)
    path.write_bytes(path.read_bytes().replace(b'"bob"', b'"eve"'))

    errors = log.verify()

    assert any(e.startswith("line 2: not valid UTF-8") for e in errors), errors
    assert any(e.startswith("line 3: entry_hash mismatch") for e in errors), errors


def test_verify_keeps_valid_multibyte_text_and_crlf_endings_intact(tmp_path: Path) -> None:
    """Edge: binary reading must not break real UTF-8 or a CRLF-converted copy."""
    path = tmp_path / "audit.jsonl"
    log = _seed(path)
    assert log.verify() == []

    # The writer escapes non-ASCII; a line holding raw UTF-8 (a re-serialised
    # copy) hashes the same once parsed, so it must still verify.
    first, second = path.read_bytes().splitlines()
    raw = json.dumps(
        json.loads(second), separators=(",", ":"), sort_keys=True, ensure_ascii=False
    ).encode("utf-8")
    assert "café ✓".encode() in raw
    path.write_bytes(first + b"\n" + raw + b"\n")
    assert log.verify() == []

    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert log.verify() == []


def test_select_skips_a_non_utf8_line_and_returns_the_rest(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = _seed(path)
    log.append(AuditEventType.SEAL_BYPASS_CREATE, "carol", "cap-2", {"bypass_uuid": "u2"})
    _insert_after_first_line(path, BAD_LINE)

    found = log.select(("seal.bypass.create",))

    assert [entry["resource_id"] for entry in found] == ["cap-1", "cap-2"]


def test_select_on_a_log_that_is_only_undecodable_bytes_finds_nothing(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    path.write_bytes(BAD_LINE * 3)

    assert AuditLog(path).select(("seal.bypass.create",)) == []
    assert len(AuditLog(path).verify()) == 3
