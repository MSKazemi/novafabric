"""A decision-log chain break fails the restore with a message an operator can act on (A98).

The refusal stays fail-closed. It names each broken log, its first broken line
and the reason, says what state the restore left behind, and points at the docs
section that lists the causes and the one workaround.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup.restore import (
    CHAIN_BREAK_DOC,
    _describe_chain_break,
    _replay_crypto_shreds,
)

REPO = Path(__file__).resolve().parents[2]


def _append_entry(path: Path, i: int) -> None:
    AuditLog(path).append(
        event_type=AuditEventType.HOLD_CREATE,
        actor="ops",
        resource_id=f"hold-{i}",
        details={"reason": "unrelated entry"},
    )


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


def test_a_fork_names_the_log_line_and_reason(tmp_path: Path, home: Path) -> None:
    # Two writers chaining onto one predecessor (releases before v0.107.0) leave
    # a line whose prev_hash names an entry that is not the line before it.
    log = tmp_path / "audit.jsonl"
    for i in range(3):
        _append_entry(log, i)
    lines = log.read_bytes().splitlines(keepends=True)
    log.write_bytes(lines[0] + lines[2])

    step = _replay_crypto_shreds(home, [log])

    assert step.ok is False
    assert f"{log}: first broken line 2: prev_hash mismatch (1 chain error(s))" in step.detail
    assert "stored=" not in step.detail  # the hashes say nothing an operator acts on


def test_a_torn_line_inside_the_log_is_named(tmp_path: Path, home: Path) -> None:
    # A crash mid-write leaves a partial line; the next append starts a new line,
    # so the torn line sits inside the log, not only at its end.
    log = tmp_path / "audit.jsonl"
    _append_entry(log, 0)
    _append_entry(log, 1)
    with log.open("ab") as fh:
        fh.write(b'{"timestamp": "2026-')
    _append_entry(log, 2)

    step = _replay_crypto_shreds(home, [log])

    assert step.ok is False
    assert f"{log}: first broken line 3: invalid JSON" in step.detail
    assert "(1 chain error(s))" in step.detail


def test_the_refusal_says_what_was_left_and_where_to_read_next(
    tmp_path: Path, home: Path
) -> None:
    log = tmp_path / "audit.jsonl"
    _append_entry(log, 0)
    with log.open("ab") as fh:
        fh.write(b"[1, 2]\n")

    detail = _replay_crypto_shreds(home, [log]).detail

    assert "No crypto-shred or erasure was replayed" in detail
    assert "the restore FAILED" in detail
    assert "must not serve reads" in detail
    assert "moved aside, not deleted" in detail
    assert "predates v0.107.0" in detail and "torn line" in detail
    assert detail.endswith(f"see {CHAIN_BREAK_DOC}")


def test_only_the_broken_log_is_named(tmp_path: Path, home: Path) -> None:
    restored, aside = tmp_path / "restored.jsonl", tmp_path / "aside.jsonl"
    _append_entry(restored, 0)
    _append_entry(aside, 0)
    with aside.open("ab") as fh:
        fh.write(b"not json\n")

    detail = _replay_crypto_shreds(home, [restored, aside]).detail

    assert f"{aside}: first broken line 2: invalid JSON" in detail
    assert str(restored) not in detail


def test_an_error_without_a_line_number_is_given_whole(tmp_path: Path) -> None:
    log = tmp_path / "audit.jsonl"
    assert (
        _describe_chain_break(log, ["unreadable: [Errno 13] Permission denied"])
        == f"{log}: unreadable: [Errno 13] Permission denied (1 chain error(s))"
    )


def test_the_linked_docs_section_exists_and_is_honest() -> None:
    path, _, anchor = CHAIN_BREAK_DOC.partition("#")
    text = (REPO / path).read_text(encoding="utf-8")
    headings = re.findall(r"^#{2,4} (.+)$", text, flags=re.MULTILINE)
    slugs = {re.sub(r"[^a-z0-9]+", "-", h.lower()).strip("-") for h in headings}
    assert anchor in slugs
    section = text.split("### Decision log chain breaks", 1)[1].split("\n## ", 1)[0]
    assert "v0.107.0" in section and "torn line" in section
    assert "NOVAFABRIC_AUDIT_LOG_PATH" in section
    assert "skips the crypto-shred replay" in section
