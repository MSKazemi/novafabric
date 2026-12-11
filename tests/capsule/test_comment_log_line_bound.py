"""``iter_comments`` reads a bounded amount of any one record.

Refusing a link or FIFO at ``comments.jsonl`` does not bound memory: a regular
file can hold a line with no end too (a sparse file of NULs, a zip-bomb member),
and iterating a text file reads a whole line however long it is. The limit is
patched down here so no test writes megabytes.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capsule import comments as comments_mod
from novafabric.capsule.comments import (
    COMMENTS_FILENAME,
    Comment,
    SubjectKind,
    append_comment,
    capsule_subject_digest,
    iter_comments,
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


def _record_len(cap: Path) -> int:
    """Length of the first record of the log, newline excluded."""
    return len((cap / COMMENTS_FILENAME).read_text().splitlines()[0])


def test_a_line_of_nuls_in_a_regular_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(comments_mod, "_MAX_RECORD_CHARS", 1024)
    cap = _capsule(tmp_path)
    (cap / COMMENTS_FILENAME).write_bytes(b"\x00" * 10_000)  # no newline anywhere
    with pytest.raises(ValueError, match="longer than 1024 characters"):
        read_comments(cap / COMMENTS_FILENAME)


def test_a_sparse_file_is_refused_without_reading_it_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(comments_mod, "_MAX_RECORD_CHARS", 1024)
    cap = _capsule(tmp_path)
    with (cap / COMMENTS_FILENAME).open("wb") as fh:
        fh.truncate(1 << 30)  # 1 GiB of NULs, sparse: no disk used
    with pytest.raises(ValueError, match="refused unread"):
        next(iter_comments(cap / COMMENTS_FILENAME))


def test_a_record_exactly_at_the_limit_still_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(tmp_path)
    comment = _comment(cap)
    append_comment(cap / COMMENTS_FILENAME, comment)
    monkeypatch.setattr(comments_mod, "_MAX_RECORD_CHARS", _record_len(cap))
    assert [c.comment_id for c in read_comments(cap / COMMENTS_FILENAME)] == [comment.comment_id]


def test_a_record_one_character_over_the_limit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(tmp_path)
    append_comment(cap / COMMENTS_FILENAME, _comment(cap))
    monkeypatch.setattr(comments_mod, "_MAX_RECORD_CHARS", _record_len(cap) - 1)
    with pytest.raises(ValueError, match=r":1: comment record longer than"):
        read_comments(cap / COMMENTS_FILENAME)


def test_a_long_second_record_names_its_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(tmp_path)
    append_comment(cap / COMMENTS_FILENAME, _comment(cap, body="short"))
    first = _record_len(cap)
    with (cap / COMMENTS_FILENAME).open("ab") as fh:
        fh.write(b"x" * (first + 50))
    monkeypatch.setattr(comments_mod, "_MAX_RECORD_CHARS", first + 10)
    with pytest.raises(ValueError, match=r":2: comment record longer than"):
        read_comments(cap / COMMENTS_FILENAME)


def test_the_default_limit_is_far_above_any_real_comment() -> None:
    assert comments_mod._MAX_RECORD_CHARS >= 1024 * 1024


def test_cli_list_with_an_endless_line_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(comments_mod, "_MAX_RECORD_CHARS", 1024)
    cap = _capsule(tmp_path)
    digest = capsule_subject_digest(cap)
    (cap / COMMENTS_FILENAME).write_bytes(b"A" * 10_000)

    result = runner.invoke(app, ["comment", "list", "--subject", digest, "--capsule", str(cap)])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "A" * 100 not in result.output
