"""The capsule's other append-only JSONL streams keep whole lines too (#273).

``CapsuleWriter`` and ``EventRecorder`` append through
``capture/_line_append.append_line``: an advisory lock around the write, and a
record whose write fails part way (the disk filled) is cut off again before the
error is raised. Every other writer of an append-only capsule stream now appends
the same way -- the registry's ``assets.jsonl`` record, ``scores.jsonl``,
``comments.jsonl``, ``attestations.jsonl``, the energy sampler's
``energy-samples.jsonl``, the A2A adapter's ``a2a-tasks.jsonl`` and the
``lineage.jsonl`` edge ``nova migrate`` adds. Each test lets one write store
half of the record and the next fail with ``ENOSPC``, then checks that the
stream holds only whole lines.

The strict score and comment readers used to reject the whole log for a partial
final record (one a process killed mid-append can still leave); they now skip
that final line, and still reject any other invalid line.

A writer killed mid-record leaves a partial final line. Before appending,
``append_line`` reads the stream's last byte. A tolerant stream (its readers
skip a line that is not JSON) gets a newline first, so the interrupted bytes
stay their own line (``nova validate`` warns about exactly that line) and the
new record parses. A strict stream (scores, comments, attestations, the
migration's lineage edge) refuses the append, so its log stays readable.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from novafabric._capsule_incomplete import torn_final_line, unparseable_whole_lines
from novafabric.capsule.comments import (
    Comment,
    SubjectKind,
    append_comment,
    iter_comments,
    read_comments,
)
from novafabric.capture import _line_append
from novafabric.capture._line_append import (
    StreamEndsInPartialRecordError,
    StreamLockBusyError,
    StreamTailUnreadableError,
    StrictAppendRefusedError,
)
from novafabric.eval.scores import (
    Score,
    ScoreSource,
    ScoreValueType,
    append_score,
    iter_scores,
    read_scores,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX O_APPEND semantics")

_DIGEST = "sha256:" + "ab" * 32
_CARD = "sha256:" + "cd" * 32
_EXAMPLE_CAPSULE = Path(__file__).parents[2] / "examples" / "capsules" / "minimal-run"


def _disk_fills_on(monkeypatch: pytest.MonkeyPatch, marker: bytes) -> dict[str, int]:
    """The first write whose bytes hold *marker* stores half; the next write to it fails.

    Writes that do not carry *marker* (other files the code under test touches)
    go through unchanged, so the injection hits only the record under test.
    """
    real = os.write
    state: dict[str, Any] = {"fd": None, "cut": 0, "failed": 0}

    def write(fd: int, data: Any) -> int:
        if state["fd"] is None and marker in bytes(data):
            state["fd"] = fd
            state["cut"] += 1
            return real(fd, bytes(data)[: len(data) // 2])
        if state["fd"] == fd:
            state["fd"] = -1  # one failure; the descriptor number may be reused later
            state["failed"] += 1
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return real(fd, data)

    monkeypatch.setattr(_line_append.os, "write", write)
    return state


def _assert_whole_lines(path: Path) -> list[dict[str, Any]]:
    raw = path.read_bytes() if path.exists() else b""
    assert raw == b"" or raw.endswith(b"\n"), f"{path.name} ends in a partial line: {raw[-40:]!r}"
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def _score(**over: object) -> Score:
    base: dict[str, object] = {
        "subject": _DIGEST,
        "name": "answer_faithfulness",
        "value": 0.82,
        "value_type": ScoreValueType.NUMERIC,
        "source": ScoreSource.JUDGE,
        "evaluator_id": "faithfulness-judge",
        "eval_card_digest": _CARD,
    }
    base.update(over)
    return Score(**base)  # type: ignore[arg-type]


def _comment(**over: object) -> Comment:
    base: dict[str, object] = {
        "subject": _DIGEST,
        "subject_kind": SubjectKind.CAPSULE,
        "author": "reviewer",
        "body": "output looks suspect, flagging for review",
    }
    base.update(over)
    return Comment(**base)  # type: ignore[arg-type]


# ── writers: a failed append leaves only whole lines ──────────────────────────


def test_asset_consumption_record_leaves_whole_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.registry.service import record_asset_consumption

    record_asset_consumption("prompt-a@1.0.0", "production", tmp_path)
    state = _disk_fills_on(monkeypatch, b"prompt-b@")
    with pytest.raises(OSError) as raised:
        record_asset_consumption("prompt-b@2.0.0", "production", tmp_path)
    assert raised.value.errno == errno.ENOSPC
    assert state == {"fd": -1, "cut": 1, "failed": 1}
    records = _assert_whole_lines(tmp_path / "assets.jsonl")
    assert [r["asset_ref"] for r in records] == ["prompt-a@1.0.0"]


def test_append_score_leaves_whole_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "scores.jsonl"
    first = _score()
    append_score(path, first)
    state = _disk_fills_on(monkeypatch, b"second-judge")
    with pytest.raises(OSError):
        append_score(path, _score(evaluator_id="second-judge"))
    assert state["cut"] == 1 and state["failed"] == 1
    _assert_whole_lines(path)
    monkeypatch.undo()
    assert [s.score_id for s in read_scores(path)] == [first.score_id]
    third = _score(evaluator_id="third-judge")
    append_score(path, third)  # the next append is a whole line of its own
    assert [s.score_id for s in read_scores(path)] == [first.score_id, third.score_id]


def test_append_comment_leaves_whole_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "comments.jsonl"
    first = _comment()
    append_comment(path, first)
    state = _disk_fills_on(monkeypatch, b"second comment")
    with pytest.raises(OSError):
        append_comment(path, _comment(body="second comment"))
    assert state["cut"] == 1 and state["failed"] == 1
    _assert_whole_lines(path)
    monkeypatch.undo()
    assert [c.comment_id for c in read_comments(path)] == [first.comment_id]


def _signer(directory: Path) -> Any:
    """A real key: the attestation record is signed before it is appended."""
    private, _public = generate_keypair(directory / "anchor-keys")
    return LocalSigner(private)


def test_attestation_digest_append_leaves_whole_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.cli.evidence import _anchor_attestation

    stream = tmp_path / "attestations.jsonl"
    stream.write_bytes(b'{"kind":"reperformance-attestation","n":1}\n')
    attestation = tmp_path / "attestation.json"
    attestation.write_text("{}")
    signer = _signer(tmp_path)
    state = _disk_fills_on(monkeypatch, b"reperformance-attestation")
    # The append fails before the ledger is reached.
    with pytest.raises(OSError):
        _anchor_attestation(tmp_path, attestation, signer)
    assert state["cut"] == 1 and state["failed"] == 1
    assert stream.read_bytes() == b'{"kind":"reperformance-attestation","n":1}\n'


class _OneReading:
    name = "one-reading"

    def available(self) -> bool:
        return True

    def read_domains_uj(self) -> dict[str, int]:
        return {"package-0": 5_000_000}


def test_energy_flush_failure_keeps_the_stream_whole_and_the_batch_for_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.energy._sampler import SAMPLES_FILE, EnergySampler

    sampler = EnergySampler(tmp_path, _OneReading(), interval_ms=10, buffer_max=100)
    sampler.sample_once()
    sampler.sample_once()
    state = _disk_fills_on(monkeypatch, b"package-0")
    sampler.flush()  # fail-open: never raises
    assert state["cut"] == 1 and state["failed"] == 1
    assert _assert_whole_lines(tmp_path / SAMPLES_FILE) == []
    monkeypatch.undo()
    sampler.flush()  # the kept batch is written once, whole
    assert len(_assert_whole_lines(tmp_path / SAMPLES_FILE)) == 2


def test_migration_lineage_edge_append_leaves_whole_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capsule_migration._converter import CapsuleMigrator

    source = tmp_path / "source"
    shutil.copytree(_EXAMPLE_CAPSULE, source)
    out = tmp_path / "out"
    state = _disk_fills_on(monkeypatch, b"migration_source")
    with pytest.raises(OSError):
        CapsuleMigrator().migrate(source=source, output=out)
    assert state["cut"] == 1 and state["failed"] == 1
    edges = _assert_whole_lines(out / "lineage.jsonl")
    assert all(e.get("edge_type") != "migration_source" for e in edges)


def test_a2a_task_log_append_leaves_whole_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    interceptors = pytest.importorskip("a2a.client.interceptors")
    from novafabric.adapters.a2a import NovaA2AInterceptor

    interceptor = NovaA2AInterceptor(tmp_path)
    card = MagicMock()
    card.name = "agent-a"
    state = _disk_fills_on(monkeypatch, b'"direction"')
    with (
        patch("novafabric.adapters.a2a.capture_environment", return_value={}),
        patch("novafabric.capture.hooks.install_all"),
        patch("novafabric.capture.hooks.uninstall_all"),
    ):
        # Capture is fail-open: the call goes on uncaptured, it does not raise.
        asyncio.run(
            interceptor.before(
                interceptors.BeforeArgs(
                    input={"q": "hello"}, method="send_message", agent_card=card
                )
            )
        )
    assert state["cut"] == 1 and state["failed"] == 1
    logs = sorted(tmp_path.rglob("a2a-tasks.jsonl"))
    assert logs, "the task log was opened"
    for log in logs:
        assert _assert_whole_lines(log) == []


# ── readers: a partial final record is skipped, nothing else is ───────────────


def test_score_readers_skip_a_partial_final_record(tmp_path: Path) -> None:
    path = tmp_path / "scores.jsonl"
    whole = _score()
    path.write_bytes(whole.model_dump_json().encode() + b'\n{"score_id":"01HX')
    assert [s.score_id for s in read_scores(path)] == [whole.score_id]
    assert [s.score_id for s in iter_scores(path)] == [whole.score_id]


def test_score_reader_skips_a_record_cut_inside_a_multibyte_character(
    tmp_path: Path,
) -> None:
    path = tmp_path / "scores.jsonl"
    whole = _score()
    cut = '{"rationale":"café'.encode()[:-1]  # half of the two-byte é
    path.write_bytes(whole.model_dump_json().encode() + b"\n" + cut)
    assert [s.score_id for s in read_scores(path, capsule_member=True)] == [whole.score_id]


def test_score_reader_still_rejects_a_final_line_that_is_json_but_not_a_score(
    tmp_path: Path,
) -> None:
    path = tmp_path / "scores.jsonl"
    path.write_bytes(_score().model_dump_json().encode() + b'\n{"not": "a score"}')
    with pytest.raises(ValueError, match=r"scores\.jsonl:2: invalid Score"):
        read_scores(path)
    with pytest.raises(ValueError, match="invalid Score"):
        list(iter_scores(path))


def test_score_reader_still_rejects_a_partial_record_that_is_not_the_last_line(
    tmp_path: Path,
) -> None:
    path = tmp_path / "scores.jsonl"
    path.write_bytes(b'{"score_id":"01HX\n' + _score().model_dump_json().encode() + b"\n")
    with pytest.raises(ValueError, match=r"scores\.jsonl:1: invalid Score"):
        read_scores(path)


def test_comment_reader_skips_a_partial_final_record(tmp_path: Path) -> None:
    path = tmp_path / "comments.jsonl"
    whole = _comment()
    path.write_bytes(whole.model_dump_json().encode() + b'\n{"comment_id":"01HX')
    assert [c.comment_id for c in read_comments(path)] == [whole.comment_id]
    assert [c.comment_id for c in iter_comments(path)] == [whole.comment_id]


def test_comment_reader_still_rejects_a_whole_invalid_line(tmp_path: Path) -> None:
    path = tmp_path / "comments.jsonl"
    path.write_bytes(b'{"comment_id":"01HX\n' + _comment().model_dump_json().encode() + b"\n")
    with pytest.raises(ValueError, match=r"comments\.jsonl:1: invalid Comment"):
        read_comments(path)


# ── an append after an interrupted one starts on a new line ──────────────────

_TORN = b'{"model_call_id":"killed","pad":"zz'


def test_an_append_after_an_interrupted_write_starts_on_a_new_line(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    path.write_bytes(b'{"n":1}\n' + _TORN)
    assert torn_final_line(tmp_path, "s.jsonl")
    with open(path, "a+b") as f:
        _line_append.append_line(f, b'{"n":3}\n')
    assert path.read_bytes() == b'{"n":1}\n' + _TORN + b'\n{"n":3}\n'
    assert not torn_final_line(tmp_path, "s.jsonl")
    # nova validate's whole-line check reports exactly the interrupted record.
    assert unparseable_whole_lines(tmp_path, "s.jsonl") == (1, 2)


def test_no_newline_is_added_after_a_whole_line_or_to_an_empty_stream(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    with open(path, "a+b") as f:
        _line_append.append_line(f, b'{"n":1}\n')
        _line_append.append_line(f, b'{"n":2}\n')
    assert path.read_bytes() == b'{"n":1}\n{"n":2}\n'


def test_a_failed_append_after_an_interrupted_write_leaves_the_stream_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "s.jsonl"
    before = b'{"n":1}\n' + _TORN
    path.write_bytes(before)
    state = _disk_fills_on(monkeypatch, b"after-the-torn-one")
    with open(path, "a+b") as f, pytest.raises(OSError):
        _line_append.append_line(f, b'{"n":"after-the-torn-one","pad":"' + b"q" * 64 + b'"}\n')
    assert state["cut"] == 1 and state["failed"] == 1
    assert path.read_bytes() == before  # the newline written first is cut off too


def test_the_capsule_writer_starts_a_new_line_after_an_interrupted_record(tmp_path: Path) -> None:
    from novafabric.capture.capsule import CapsuleWriter

    writer = CapsuleWriter("run-1", tmp_path)
    writer.open()
    writer.append_model_call({"model_call_id": "m1"})
    stream = writer.capsule_dir / "model-calls.jsonl"
    with open(stream, "ab") as raw:
        raw.write(_TORN)  # a writer killed mid-record
    writer.append_model_call({"model_call_id": "m2"})
    lines = stream.read_bytes().splitlines()
    assert lines[1] == _TORN
    assert json.loads(lines[2])["model_call_id"] == "m2"
    assert unparseable_whole_lines(writer.capsule_dir, "model-calls.jsonl") == (1, 2)
    assert not torn_final_line(writer.capsule_dir, "model-calls.jsonl")


@pytest.mark.parametrize(
    ("append", "name", "read"),
    [
        (lambda d: append_score(d / "scores.jsonl", _score(evaluator_id="after")),
         "scores.jsonl", lambda d: read_scores(d / "scores.jsonl")),
        (lambda d: append_comment(d / "comments.jsonl", _comment(body="after")),
         "comments.jsonl", lambda d: read_comments(d / "comments.jsonl")),
    ],
    ids=["scores", "comments"],
)
def test_strict_appends_after_an_interrupted_record_are_refused(
    tmp_path: Path, append: Any, name: str, read: Any
) -> None:
    whole = (_score() if name == "scores.jsonl" else _comment()).model_dump_json().encode()
    before = whole + b"\n" + _TORN
    (tmp_path / name).write_bytes(before)
    assert len(read(tmp_path)) == 1  # the partial final record is skipped
    with pytest.raises(StreamEndsInPartialRecordError, match=f"{name}: the last line is a partial"):
        append(tmp_path)
    assert (tmp_path / name).read_bytes() == before  # nothing written
    assert len(read(tmp_path)) == 1  # and the log still reads as before


def test_a_strict_refusal_is_a_capsule_entry_error() -> None:
    from novafabric._capsule_fs import CapsuleEntryError

    assert issubclass(StreamEndsInPartialRecordError, CapsuleEntryError)


def test_attestation_append_after_an_interrupted_record_is_refused(tmp_path: Path) -> None:
    from novafabric.cli.evidence import _anchor_attestation

    stream = tmp_path / "attestations.jsonl"
    stream.write_bytes(_TORN)
    attestation = tmp_path / "attestation.json"
    attestation.write_text("{}")
    with pytest.raises(StreamEndsInPartialRecordError, match="attestations.jsonl"):
        _anchor_attestation(tmp_path, attestation, _signer(tmp_path))
    assert stream.read_bytes() == _TORN


def test_a_strict_stream_ending_in_whole_json_without_a_newline_gets_one(
    tmp_path: Path,
) -> None:
    path = tmp_path / "scores.jsonl"
    first = _score()
    path.write_bytes(first.model_dump_json().encode())  # hand-edited: no final newline
    second = _score(evaluator_id="second")
    append_score(path, second)
    assert [s.score_id for s in read_scores(path)] == [first.score_id, second.score_id]


def test_a_strict_append_refuses_an_unterminated_final_line_longer_than_the_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import novafabric._capsule_incomplete as incomplete

    monkeypatch.setattr(incomplete, "MAX_TAIL_BYTES", 16)
    path = tmp_path / "s.jsonl"
    before = b'{"n":1}\n{"n":2,"pad":"' + b"p" * 64 + b'"}'  # whole, but too long to judge
    path.write_bytes(before)
    with open(path, "a+b") as f, pytest.raises(StreamTailUnreadableError):
        _line_append.append_line(f, b'{"n":3}\n', strict=True, name="s.jsonl")
    assert path.read_bytes() == before
    assert incomplete.strict_append_refused(tmp_path, "s.jsonl")  # the same rule


def test_a_tolerant_stream_heals_and_reads_back(tmp_path: Path) -> None:
    from novafabric.capture.capsule import CapsuleWriter
    from novafabric.serve.capsule_loader import load_jsonl_counted

    writer = CapsuleWriter("run-1", tmp_path)
    writer.open()
    writer.append_model_call({"model_call_id": "m1"})
    with open(writer.capsule_dir / "model-calls.jsonl", "ab") as raw:
        raw.write(_TORN)
    writer.append_model_call({"model_call_id": "m2"})
    records, skipped = load_jsonl_counted(writer.capsule_dir, "model-calls.jsonl")
    assert [r["model_call_id"] for r in records] == ["m1", "m2"]
    assert skipped == 1


def _validate_capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / "run-1"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: run-1\nstatus: success\n")
    for name in ("trace.jsonl", "tool-calls.jsonl", "assets.jsonl", "model-calls.jsonl"):
        (capsule / name).write_bytes(b"")
    return capsule


def test_nova_validate_warns_about_exactly_the_healed_line(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app

    capsule = _validate_capsule(tmp_path)
    stream = capsule / "file_events.jsonl"  # an event-recorder stream, not one of the four
    stream.write_bytes(b'{"path":"/a"}\n' + _TORN)
    with open(stream, "a+b") as f:
        _line_append.append_line(f, b'{"path":"/c"}\n')
    result = CliRunner().invoke(app, ["validate", str(capsule)])
    flat = " ".join(result.output.split())
    assert "file_events.jsonl: 1 line(s) are not valid JSON objects (first at line 2)" in flat, flat
    assert "partial record" not in flat, flat


# ── EACCES fallback, energy buffer bound, U+2028 in a score ──────────────────


_WRITE_ONLY = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="root reads any file"
)


@_WRITE_ONLY
def test_a_tolerant_stream_the_owner_may_only_write_is_still_appended(tmp_path: Path) -> None:
    from novafabric._capsule_fs import open_capsule_member_for_write

    path = tmp_path / "w.jsonl"
    path.write_bytes(b'{"n":1}\n')
    path.chmod(0o200)
    try:
        with open_capsule_member_for_write(path, mode="a") as f:  # O_RDWR refused: write-only
            _line_append.append_line(f, b'{"n":2}\n')
    finally:
        path.chmod(0o600)
    assert path.read_bytes() == b'{"n":1}\n{"n":2}\n'


@_WRITE_ONLY
@pytest.mark.parametrize("content", [b'{"n":1}\n' + _TORN, b'{"n":1}\n'], ids=["torn", "whole"])
def test_a_strict_stream_whose_tail_cannot_be_read_is_refused(
    tmp_path: Path, content: bytes
) -> None:
    path = tmp_path / "scores.jsonl"
    path.write_bytes(content)
    path.chmod(0o200)
    try:
        with pytest.raises(StrictAppendRefusedError):  # not judged, so never glued onto
            append_score(path, _score())
    finally:
        path.chmod(0o600)
    assert path.read_bytes() == content


def test_a_strict_tail_is_judged_through_a_read_only_open_without_pread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(os, "pread", raising=False)
    path = tmp_path / "s.jsonl"
    path.write_bytes(b'{"n":1}\n' + _TORN)
    with open(path, "ab") as f, pytest.raises(StreamEndsInPartialRecordError):  # write-only
        _line_append.append_line(f, b'{"n":2}\n', strict=True, name="s.jsonl", path=path)
    assert path.read_bytes() == b'{"n":1}\n' + _TORN
    path.write_bytes(b'{"n":1}')  # whole JSON, no newline: judged whole, newline added
    with open(path, "ab") as f:
        _line_append.append_line(f, b'{"n":2}\n', strict=True, name="s.jsonl", path=path)
    assert path.read_bytes() == b'{"n":1}\n{"n":2}\n'


def test_a_strict_append_without_a_path_on_a_write_only_descriptor_is_refused(
    tmp_path: Path,
) -> None:
    path = tmp_path / "s.jsonl"
    path.write_bytes(b'{"n":1}\n')
    with open(path, "ab") as f, pytest.raises(StreamTailUnreadableError):
        _line_append.append_line(f, b'{"n":2}\n', strict=True, name="s.jsonl")
    assert path.read_bytes() == b'{"n":1}\n'


@pytest.mark.skipif(_line_append._fcntl is None, reason="flock is POSIX-only")
def test_a_strict_append_refuses_when_the_lock_stays_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl

    path = tmp_path / "s.jsonl"
    path.write_bytes(b'{"n":1}\n')
    monkeypatch.setattr(_line_append, "LOCK_WAIT_S", 0.05)
    holder = os.open(path, os.O_WRONLY | os.O_APPEND)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX)
        with open(path, "a+b") as f, pytest.raises(StreamLockBusyError):
            _line_append.append_line(f, b'{"n":2}\n', strict=True, name="s.jsonl", path=path)
        assert path.read_bytes() == b'{"n":1}\n'
        with open(path, "a+b") as f:  # a tolerant append still goes ahead, unlocked
            _line_append.append_line(f, b'{"n":3}\n')
    finally:
        os.close(holder)
    assert path.read_bytes() == b'{"n":1}\n{"n":3}\n'


# ── migration: strict streams are checked first, nothing half-built is left ──


def _migration_source(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    shutil.copytree(_EXAMPLE_CAPSULE, source)
    return source


@pytest.mark.parametrize("name", ["scores.jsonl", "comments.jsonl", "lineage.jsonl"])
def test_migration_refuses_a_source_whose_strict_stream_ends_in_a_partial_record(
    tmp_path: Path, name: str
) -> None:
    from novafabric.capsule_migration._converter import CapsuleMigrationError, CapsuleMigrator

    source = _migration_source(tmp_path)
    (source / name).write_bytes(_TORN)
    out = tmp_path / "out"
    with pytest.raises(CapsuleMigrationError, match=f"{name}: the last line is a partial"):
        CapsuleMigrator().migrate(source=source, output=out)
    assert not out.exists()  # refused before anything was copied


def test_migration_keeps_an_unterminated_final_line_unterminated(tmp_path: Path) -> None:
    from novafabric.capsule_migration._converter import SOURCE_VERSION, CapsuleMigrator

    source = _migration_source(tmp_path)
    record = json.dumps({"span_id": "s1", "schema_version": SOURCE_VERSION})
    (source / "trace.jsonl").write_bytes(record.encode() + b"\n" + _TORN)
    out = tmp_path / "out"
    result = CapsuleMigrator().migrate(source=source, output=out)
    assert "trace.jsonl" in result.files_updated
    migrated = (out / "trace.jsonl").read_bytes()
    assert migrated.endswith(b"\n" + _TORN)  # still a partial final line, still reported
    assert torn_final_line(out, "trace.jsonl")


def test_a_migration_that_fails_part_way_removes_its_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capsule_migration._converter import CapsuleMigrator

    source = _migration_source(tmp_path)
    out = tmp_path / "out"

    def fail(*_a: Any, **_k: Any) -> str:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(CapsuleMigrator, "_write_migration_edge", fail)
    with pytest.raises(OSError):
        CapsuleMigrator().migrate(source=source, output=out)
    assert not out.exists()
    monkeypatch.undo()
    CapsuleMigrator().migrate(source=source, output=out)  # a re-run is not refused
    assert (out / "capsule.yaml").exists()


@pytest.mark.parametrize("refusal", ["exists", "source-link"])
def test_a_migration_never_removes_a_directory_it_did_not_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    from novafabric.capsule_migration import _converter

    source = _migration_source(tmp_path)
    out = tmp_path / "out"

    def someone_else_made_it(*_a: Any, **_k: Any) -> None:
        # Another process creates the output after migrate's check; the copy is
        # then refused before it made anything of its own.
        out.mkdir()
        (out / "theirs.txt").write_text("keep")
        if refusal == "exists":
            raise FileExistsError(str(out))
        raise _converter.CapsuleMigrationLinkError("inputs/x goes through a symlink")

    monkeypatch.setattr(_converter, "copy_capsule_tree", someone_else_made_it)
    with pytest.raises((FileExistsError, _converter.CapsuleMigrationLinkError)):
        _converter.CapsuleMigrator().migrate(source=source, output=out)
    assert (out / "theirs.txt").read_text() == "keep"


def test_energy_sampler_bounds_its_buffer_while_flushes_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.energy import _sampler
    from novafabric.energy._sampler import SAMPLES_FILE, EnergySampler

    def refuse(*_a: Any, **_k: Any) -> Any:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    sampler = EnergySampler(tmp_path, _OneReading(), interval_ms=10, buffer_max=2, max_pending=5)
    monkeypatch.setattr(_sampler, "open_capsule_member_for_write", refuse)
    for _ in range(12):
        sampler.sample_once()  # every flush fails
    assert len(sampler._buffer) == 5  # bounded: the oldest 7 were dropped
    monkeypatch.undo()
    sampler.flush()
    records = _assert_whole_lines(tmp_path / SAMPLES_FILE)
    assert records[0]["gap"] is True and records[0]["dropped_samples"] == 7
    assert records[0]["domains_uj"] == {}
    assert len(records) == 6 and all(r["gap"] is False for r in records[1:])
    sampler.sample_once()
    sampler.sample_once()  # a later flush writes no second marker
    assert len(_assert_whole_lines(tmp_path / SAMPLES_FILE)) == 8


def test_a_score_holding_u2028_reads_back(tmp_path: Path) -> None:
    path = tmp_path / "scores.jsonl"
    score = _score(evaluator_id="judge\u2028line\u0085next")
    append_score(path, score)
    assert "\u2028" in path.read_text(encoding="utf-8")  # written unescaped
    assert [s.evaluator_id for s in read_scores(path)] == [score.evaluator_id]
    assert [s.evaluator_id for s in read_scores(path, capsule_member=True)] == [
        score.evaluator_id
    ]
