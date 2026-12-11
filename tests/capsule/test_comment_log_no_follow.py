"""``comments.jsonl`` is opened like every other capsule member: no link, no FIFO.

``iter_comments`` used ``Path.open``: a ``comments.jsonl`` symlinked to
``/dev/zero`` grew one line until memory ran out, one linked to a file outside
the capsule was read and printed, and a FIFO blocked ``nova comment list``
forever. The CLI also let ``CapsuleEntryError`` escape as a traceback from
``nova comment add`` (a linked log, a capsule holding a symlink).

No test opens ``/dev/zero`` or a FIFO for reading: the refusal happens at
``open`` (``O_NOFOLLOW`` / ``O_NONBLOCK`` + ``fstat``), and a regression would hang
or exhaust memory, so the link targets are ordinary files.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capsule.comments import (
    COMMENTS_FILENAME,
    Comment,
    SubjectKind,
    append_comment,
    capsule_subject_digest,
    read_comments,
)
from novafabric.cli.main import app

runner = CliRunner()


def _capsule(tmp_path: Path) -> Path:
    cap = tmp_path / "capsule"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: 01HXAY7M5JZ8R7K4P9DPBYK2WX\n")
    return cap


def _comment(cap: Path, body: str = "looks fine") -> Comment:
    return Comment(
        subject=capsule_subject_digest(cap),
        subject_kind=SubjectKind.CAPSULE,
        author="alice",
        body=body,
    )


def test_missing_log_is_still_empty(tmp_path: Path) -> None:
    assert read_comments(_capsule(tmp_path) / COMMENTS_FILENAME) == []


def test_regular_log_still_reads(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    comment = _comment(cap)
    append_comment(cap / COMMENTS_FILENAME, comment)
    assert [c.comment_id for c in read_comments(cap / COMMENTS_FILENAME)] == [comment.comment_id]


def test_symlinked_log_is_refused_not_read(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    elsewhere = tmp_path / "elsewhere.jsonl"
    append_comment(elsewhere, _comment(cap, body="outside the capsule"))
    (cap / COMMENTS_FILENAME).symlink_to(elsewhere)
    with pytest.raises(ValueError, match="comment log refused"):
        read_comments(cap / COMMENTS_FILENAME)


def test_dangling_symlinked_log_is_refused(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    (cap / COMMENTS_FILENAME).symlink_to(tmp_path / "nowhere.jsonl")
    with pytest.raises(ValueError, match="comment log refused"):
        read_comments(cap / COMMENTS_FILENAME)


def test_directory_at_log_name_is_refused(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    (cap / COMMENTS_FILENAME).mkdir()
    with pytest.raises(ValueError, match="comment log refused"):
        read_comments(cap / COMMENTS_FILENAME)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs mkfifo")
def test_fifo_log_is_refused_without_blocking(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    os.mkfifo(cap / COMMENTS_FILENAME)
    with pytest.raises(ValueError, match="comment log refused"):
        read_comments(cap / COMMENTS_FILENAME)


def test_linked_capsule_root_is_still_read(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    comment = _comment(cap)
    append_comment(cap / COMMENTS_FILENAME, comment)
    alias = tmp_path / "latest"
    alias.symlink_to(cap, target_is_directory=True)
    assert [c.comment_id for c in read_comments(alias / COMMENTS_FILENAME)] == [comment.comment_id]


def test_cli_list_with_linked_log_exits_1(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    digest = capsule_subject_digest(cap)
    elsewhere = tmp_path / "elsewhere.jsonl"
    append_comment(elsewhere, _comment(cap, body="outside the capsule"))
    (cap / COMMENTS_FILENAME).symlink_to(elsewhere)

    result = runner.invoke(
        app, ["comment", "list", "--subject", digest, "--capsule", str(cap)]
    )

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "outside the capsule" not in result.output


def test_cli_add_to_linked_log_exits_1_and_writes_nothing(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    digest = capsule_subject_digest(cap)
    target = tmp_path / "target.jsonl"
    target.write_text("")
    (cap / COMMENTS_FILENAME).symlink_to(target)

    result = runner.invoke(
        app,
        ["comment", "add", "--subject", digest, "--capsule", str(cap), "--body", "hello"],
    )

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert target.read_text() == ""


def test_cli_add_on_capsule_holding_a_symlink_exits_2(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    (cap / "inputs.txt").symlink_to(outside)

    result = runner.invoke(app, ["comment", "add", "--subject", str(cap), "--body", "hello"])

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert not (cap / COMMENTS_FILENAME).exists()
