"""A JSONL append cut short by a full disk leaves no partial line behind (#273).

``write(2)`` on a filling disk can store the first bytes of a record and then
fail. Through a buffered file object those bytes stayed in the stream as a line
with no newline, and the next record written was glued onto it, so both records
were lost to every reader. Both capture writers (``CapsuleWriter`` and
``EventRecorder``) now append through ``capture/_line_append.append_line``,
which holds an advisory ``flock`` around the write (so cooperating writers in
other processes never interleave) and cuts the partial record off again -- unless
an unlocked writer appended after it, whose record is never removed.

The unit tests inject the short write; one test lets the kernel do it for real
with a file-size limit (``RLIMIT_FSIZE``) in a child process, which behaves like
a disk that fills mid-record.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture import _line_append
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.event_recorder import EventRecorder

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX O_APPEND semantics")


def _short_write_then_enospc(
    monkeypatch: pytest.MonkeyPatch,
    *,
    before_failing: Any = None,
    error: BaseException | None = None,
) -> dict[str, int]:
    """The next write stores half its bytes; the write after it fails (ENOSPC by default)."""
    real = os.write
    state = {"calls": 0}

    def write(fd: int, data: Any) -> int:
        state["calls"] += 1
        if state["calls"] == 1:
            return real(fd, bytes(data)[: len(data) // 2])
        if before_failing is not None:
            before_failing()
        raise error if error is not None else OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(_line_append.os, "write", write)
    return state


def _lines(path: Path) -> list[bytes]:
    return path.read_bytes().split(b"\n")


def test_append_line_removes_the_partial_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "s.jsonl"
    path.write_bytes(b'{"n":1}\n')
    _short_write_then_enospc(monkeypatch)
    with open(path, "ab") as f, pytest.raises(OSError) as raised:
        _line_append.append_line(f, b'{"n":2,"pad":"' + b"x" * 64 + b'"}\n')
    assert raised.value.errno == errno.ENOSPC
    assert path.read_bytes() == b'{"n":1}\n'


def test_append_line_writes_a_whole_record(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    with open(path, "ab") as f:
        _line_append.append_line(f, b'{"n":1}\n')
        _line_append.append_line(f, b'{"n":2}\n')
    assert path.read_bytes() == b'{"n":1}\n{"n":2}\n'


def test_an_interruption_between_partial_writes_removes_the_partial_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "s.jsonl"
    path.write_bytes(b'{"n":1}\n')
    _short_write_then_enospc(monkeypatch, error=KeyboardInterrupt())
    with open(path, "ab") as f, pytest.raises(KeyboardInterrupt):
        _line_append.append_line(f, b'{"n":2,"pad":"' + b"k" * 64 + b'"}\n')
    assert path.read_bytes() == b'{"n":1}\n'


@pytest.mark.skipif(_line_append._fcntl is None, reason="flock is POSIX-only")
def test_the_append_holds_an_exclusive_lock_while_it_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl

    path = tmp_path / "s.jsonl"
    path.write_bytes(b"")
    real = os.write
    seen: list[bool] = []

    def write(fd: int, data: Any) -> int:
        # A second open file description (another writer) cannot take the lock now.
        probe = os.open(path, os.O_WRONLY | os.O_APPEND)
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            seen.append(False)
        except BlockingIOError:
            seen.append(True)
        finally:
            os.close(probe)
        return real(fd, data)

    monkeypatch.setattr(_line_append.os, "write", write)
    with open(path, "ab") as f:
        _line_append.append_line(f, b'{"n":1}\n')
    assert seen == [True]
    assert path.read_bytes() == b'{"n":1}\n'


@pytest.mark.skipif(_line_append._fcntl is None, reason="flock is POSIX-only")
def test_a_lock_held_forever_never_stalls_the_append(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl

    path = tmp_path / "s.jsonl"
    path.write_bytes(b"")
    monkeypatch.setattr(_line_append, "LOCK_WAIT_S", 0.05)
    holder = os.open(path, os.O_WRONLY | os.O_APPEND)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX)
        with open(path, "ab") as f:
            _line_append.append_line(f, b'{"n":1}\n')  # appends unlocked after the wait
    finally:
        os.close(holder)
    assert path.read_bytes() == b'{"n":1}\n'


def test_append_line_never_cuts_another_writers_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unlocked writer appended after the partial record: nothing is truncated."""
    path = tmp_path / "s.jsonl"
    path.write_bytes(b"")

    # os.write is patched module-wide: the other writer uses the real one.
    real_write = os.write

    def append_other() -> None:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND)
        try:
            real_write(fd, b'{"other":1}\n')
        finally:
            os.close(fd)

    _short_write_then_enospc(monkeypatch, before_failing=append_other)
    with open(path, "ab") as f, pytest.raises(OSError):
        _line_append.append_line(f, b'{"n":2,"pad":"' + b"y" * 64 + b'"}\n')
    data = path.read_bytes()
    assert data.endswith(b'{"other":1}\n'), data  # the other record survives
    assert data.startswith(b'{"n":2'), data  # our partial is left: readers report it
    from novafabric._capsule_incomplete import unparseable_whole_lines

    assert unparseable_whole_lines(tmp_path, "s.jsonl") == (1, 1)  # validate warns about it


def test_capsule_writer_leaves_whole_lines_after_enospc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = CapsuleWriter("run-1", tmp_path)
    writer.open()
    writer.append_model_call({"model_call_id": "m1"})
    state = _short_write_then_enospc(monkeypatch)
    with pytest.raises(OSError):
        writer.append_model_call({"model_call_id": "m2", "pad": "z" * 64})
    assert state["calls"] == 2
    monkeypatch.undo()
    writer.append_model_call({"model_call_id": "m3"})
    lines = [ln for ln in _lines(writer.capsule_dir / "model-calls.jsonl") if ln]
    assert [json.loads(ln)["model_call_id"] for ln in lines] == ["m1", "m3"]


def test_event_recorder_counts_the_drop_and_leaves_whole_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = EventRecorder(capsule_dir=tmp_path, run_id="r", capsule_id="r")
    recorder.record_file_event("write", "/a")
    _short_write_then_enospc(monkeypatch)
    recorder.record_file_event("write", "/b" + "x" * 64)  # fail-open: never raises
    monkeypatch.undo()
    recorder.record_file_event("write", "/c")
    assert recorder.drop_counts == {"file_events.jsonl": 1}
    lines = [ln for ln in _lines(tmp_path / "file_events.jsonl") if ln]
    assert [json.loads(ln)["path"] for ln in lines] == ["/a", "/c"]


_FSIZE_DRIVER = textwrap.dedent(
    """
    import json, resource, signal, sys
    from pathlib import Path
    from novafabric.capture.capsule import CapsuleWriter

    writer = CapsuleWriter("run-1", Path(sys.argv[1]))
    writer.open()
    writer.append_model_call({"model_call_id": "m1"})
    size = (writer.capsule_dir / "model-calls.jsonl").stat().st_size
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)  # EFBIG instead of a signal
    resource.setrlimit(resource.RLIMIT_FSIZE, (size + 40, resource.RLIM_INFINITY))
    try:
        writer.append_model_call({"model_call_id": "m2", "pad": "b" * 200})
    except OSError as exc:
        print("errno", exc.errno)
    resource.setrlimit(
        resource.RLIMIT_FSIZE, (resource.RLIM_INFINITY, resource.RLIM_INFINITY)
    )
    writer.append_model_call({"model_call_id": "m3"})
    """
)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="RLIMIT_FSIZE short write")
def test_a_real_short_write_leaves_whole_lines(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k != "NOVAFABRIC_CAPSULE_DIR"}
    done = subprocess.run(
        [sys.executable, "-c", _FSIZE_DRIVER, str(tmp_path)],
        env=env, capture_output=True, text=True, timeout=120, check=False,
    )
    assert done.returncode == 0, done.stderr
    assert f"errno {errno.EFBIG}" in done.stdout, done.stdout
    data = (tmp_path / "run-1" / "model-calls.jsonl").read_bytes()
    assert data.endswith(b"\n")
    ids = [json.loads(ln)["model_call_id"] for ln in data.splitlines() if ln]
    assert ids == ["m1", "m3"]
