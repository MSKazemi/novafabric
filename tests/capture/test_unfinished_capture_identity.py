"""A capture killed right after it started still says which call it was, or that nobody knows.

The run's lock beside the capsule carries one allow-listed line (``capture/_run_lock.py``).
Nothing is guessed: no line, a cut line, a malformed or a contradictory one is "not known".
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from novafabric._capsule_incomplete import (
    incomplete_capsule_kind,
    incomplete_capsule_message,
    unfinished_call,
)
from novafabric.capture import _run_lock, recover
from novafabric.capture.capsule import CapsuleWriter
from novafabric.evidence.ray_attempts import aggregate_ray_attempts

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX flock and kills")

LOGICAL = "01KTESTCA11" + "0" * 15
PARENT = "01KTESTPARENT" + "0" * 13
RUN = "01KTESTRVN0000000000000000"
CALL = {"framework": "ray", "logical_id": LOGICAL, "parent_run_id": PARENT}

#: A captured Ray call that is killed: in the call, or between the lock and its call record.
_KILLED = """
import os, signal, sys
from pathlib import Path
from novafabric.adapters.ray_core import RayInvocation, capture_task
from novafabric.capture import _run_lock

def die(*_args):
    os.kill(os.getpid(), signal.SIGKILL)

if sys.argv[2] == "before-record":
    _run_lock.record_identity = die
capture_task("t", data_dir=Path(sys.argv[1]))(die)(
    nova_context=RayInvocation(sys.argv[3], sys.argv[4])
)
"""


def _killed(store: Path, when: str) -> Path:
    done = subprocess.run(
        [sys.executable, "-c", _KILLED, str(store), when, LOGICAL, PARENT],
        capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == -9, done.stderr
    (capsule,) = [d for d in store.iterdir() if d.is_dir()]
    assert incomplete_capsule_kind(capsule) == "no-manifest"
    return capsule


def _doctor(store: Path) -> str:
    done = subprocess.run(
        [sys.executable, "-m", "novafabric.cli.main", "doctor", "--recover",
         "--capsules", str(store)],
        capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def _lock(store: Path, text: str) -> None:
    _run_lock.lock_path(store, RUN).write_text(text)


def test_a_call_killed_right_after_start_is_named(tmp_path: Path) -> None:
    capsule = _killed(tmp_path, "in-call")
    assert unfinished_call(capsule) == CALL
    message = incomplete_capsule_message("no-manifest", capsule)
    assert message.startswith(incomplete_capsule_message("no-manifest"))
    assert LOGICAL in message and PARENT in message

    report = aggregate_ray_attempts([capsule], expected_logical_ids=[LOGICAL])
    (rejected,) = report.rejected
    assert (rejected.name, rejected.reason) == (capsule.name, "incomplete_capture")
    assert (rejected.logical_id, rejected.parent_run_id) == (LOGICAL, PARENT)
    # Named, and still not an attempt that can be used.
    assert (report.operations, report.missing_logical_ids) == ([], [LOGICAL])
    assert report.missing_parent_run_ids == [PARENT]
    assert report.unexpected_logical_ids == []
    other = aggregate_ray_attempts([capsule], expected_logical_ids=[PARENT])
    assert (other.missing_logical_ids, other.unexpected_logical_ids) == ([PARENT], [LOGICAL])

    out = _doctor(tmp_path)
    assert f"unfinished {capsule.name}" in out
    assert f"call: framework ray, logical_id {LOGICAL}, parent_run_id {PARENT}" in out
    assert unfinished_call(capsule) == CALL  # looking changed nothing


def test_a_process_killed_between_the_two_writes_leaves_not_known(tmp_path: Path) -> None:
    capsule = _killed(tmp_path, "before-record")
    lock = _run_lock.lock_path(tmp_path, capsule.name)
    assert lock.read_text().startswith("host ") and not _run_lock.is_held(lock)
    assert unfinished_call(capsule) is None
    message = incomplete_capsule_message("no-manifest", capsule)
    assert message == incomplete_capsule_message("no-manifest")
    (rejected,) = aggregate_ray_attempts([capsule]).rejected
    assert (rejected.logical_id, rejected.parent_run_id) == (None, None)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "host h\n",
        f"host h\ncall framework=ray logical_id={LOGICAL}",  # cut before its newline
        f"call framework=ray logical_id={LOGICAL} parent_run_id=0123\n",
        f"call logical_id={LOGICAL}\ncall logical_id={PARENT}\n",
        f"call logical_id={LOGICAL} logical_id={PARENT}\n",
        "call note=hello\n",
        "call \n",
    ],
)
def test_an_old_cut_or_contradictory_record_is_not_known(tmp_path: Path, text: str) -> None:
    (tmp_path / RUN).mkdir()
    _lock(tmp_path, text)
    assert unfinished_call(tmp_path / RUN) is None


def test_a_missing_parent_is_none_and_a_later_versions_key_is_ignored(tmp_path: Path) -> None:
    (tmp_path / RUN).mkdir()
    _lock(tmp_path, f"host h\ncall framework=ray logical_id={LOGICAL} later=x\n")
    assert unfinished_call(tmp_path / RUN) == {"framework": "ray", "logical_id": LOGICAL}


@pytest.mark.parametrize(
    "values",
    [
        {"framework": "ray", "prompt": "hello"},
        {"framework": "ray", "logical_id": "free text"},
        {"framework": "ray\ndetached"},
        {"framework": "x" * 33},
        {},
    ],
)
def test_only_allow_listed_identifiers_are_written(tmp_path: Path, values: dict[str, str]) -> None:
    fd = _run_lock.take(tmp_path, RUN)
    assert fd is not None
    lock = _run_lock.lock_path(tmp_path, RUN)
    before = lock.read_text()
    _run_lock.record_identity(fd, values)
    assert lock.read_text() == before
    _run_lock.release(tmp_path, RUN, fd)


def test_a_short_write_leaves_no_part_for_the_next_line_to_join(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fd = _run_lock.take(tmp_path, RUN)
    assert fd is not None
    lock = _run_lock.lock_path(tmp_path, RUN)
    before = lock.read_text()
    real = os.write
    with monkeypatch.context() as patched:
        patched.setattr(os, "write", lambda f, data: real(f, data[: len(data) // 2]))
        _run_lock.record_identity(fd, CALL)
    _run_lock.record_group(fd, os.getpgrp())
    assert lock.read_text() == f"{before}pgid {os.getpgrp()}\n"
    assert _run_lock.group_alive(lock)
    _run_lock.release(tmp_path, RUN, fd)


def test_the_call_record_changes_no_other_answer_of_the_lock(tmp_path: Path) -> None:
    fd = _run_lock.take(tmp_path, RUN, detached=True)
    assert fd is not None
    _run_lock.record_identity(fd, CALL)
    _run_lock.record_no_maskers(fd)
    lock = _run_lock.lock_path(tmp_path, RUN)
    assert _run_lock.is_held(lock) and _run_lock.is_detached(lock)
    assert _run_lock.had_no_maskers(tmp_path, RUN) and not _run_lock.group_alive(lock)
    assert _run_lock.identity_of(tmp_path, RUN) == CALL
    _run_lock.release(tmp_path, RUN, fd)


def test_recovery_keeps_the_call_when_it_removes_the_lock(tmp_path: Path) -> None:
    writer = CapsuleWriter(RUN, tmp_path)
    writer.open()
    writer.record_identity(CALL)
    (tmp_path / RUN / "trace.jsonl").write_text("{}\n")
    writer.release_lock(keep_file=True)

    (outcome,) = recover.recover_capsules(tmp_path)
    assert outcome.status == "recovered"
    assert not _run_lock.lock_path(tmp_path, RUN).exists()
    assert json.loads((tmp_path / RUN / "recovered.json").read_text())["call"] == CALL
    assert unfinished_call(tmp_path / RUN) == CALL


def test_a_fifo_at_the_lock_name_does_not_hang_a_reader(tmp_path: Path) -> None:
    (tmp_path / RUN).mkdir()
    os.mkfifo(_run_lock.lock_path(tmp_path, RUN))
    assert unfinished_call(tmp_path / RUN) is None


def test_a_fifo_at_the_lock_name_does_not_hang_recovery(tmp_path: Path) -> None:
    capsule = tmp_path / RUN
    capsule.mkdir()
    (capsule / "model-calls.jsonl").write_text("{}\n")
    lock = _run_lock.lock_path(tmp_path, RUN)
    os.mkfifo(lock)
    # A process of its own: where the probe waits for a writer, only a kill ends it.
    probe = "import sys; from pathlib import Path; from novafabric.capture import _run_lock;"
    done = subprocess.run(
        [sys.executable, "-c", probe + "print(_run_lock.is_held(Path(sys.argv[1])))", str(lock)],
        capture_output=True, text=True, timeout=60,
    )
    # Not a lock that nova wrote, so the run is not known to be dead and is left alone.
    assert done.stdout.strip() == "True", done.stderr
    assert [o.status for o in recover.recover_capsules(tmp_path)] == ["running"]
