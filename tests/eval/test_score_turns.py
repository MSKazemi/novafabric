"""Writers that look in a capsule's scores and then append take turns.

Each test makes two writers meet between the look and the append, if both can get there.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import typer
from _sealed_capsule import seal_home, sealed_capsule
from interop.test_mlflow_feedback import TRACE, FakeClient, assessment

from eval.test_inspect_eval_log import _members, _write
from novafabric.cli import eval_interop
from novafabric.eval import inspect_eval_log, inspect_interop, score_store, score_submission
from novafabric.eval.inspect_interop import InspectLogError
from novafabric.eval.score_submission import ScoresStreamBusyError, submit
from novafabric.eval.scores import SCORES_FILENAME, effective_scores, read_scores
from novafabric.interop.mlflow_feedback import import_feedback

_SPAN = "sha256:" + "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
_CARD = "sha256:" + "c" * 64
_ID = "01HZY0000000000000000000BB"
_INSPECT_LOG = Path(__file__).parents[1] / "fixtures" / "inspect_log_valid.json"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)


def _capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: 01HZY0000000000000000000AA\n")
    (capsule / "trace.jsonl").write_text(json.dumps({"span_digest": _SPAN}) + "\n")
    return capsule


def _meet_in(monkeypatch: pytest.MonkeyPatch, module: ModuleType, name: str) -> None:
    meet = threading.Barrier(2)
    real = getattr(module, name)

    def meeting(*args: Any, **kwargs: Any) -> Any:
        with contextlib.suppress(threading.BrokenBarrierError):  # the other waits its turn
            meet.wait(2)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, meeting)


def _twice(action: Callable[[], Any]) -> list[Any]:
    """Call *action* from two threads at once; what each returned or raised."""
    results: list[Any] = [None, None]

    def run(number: int) -> None:
        try:
            results[number] = action()
        except BaseException as exc:  # noqa: BLE001 -- the test looks at it
            results[number] = exc

    threads = [threading.Thread(target=run, args=(number,)) for number in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not any(thread.is_alive() for thread in threads), "a writer is stuck"
    return results


def _submit(capsule: Path, tmp_path: Path) -> score_submission.SubmitResult:
    return submit(
        capsule,
        name="correct",
        value=0.5,
        value_type="numeric",
        evaluator_id="made-up-check",
        subject=_SPAN,
        eval_card_digest=_CARD,
        score_id=_ID,
        db_path=tmp_path / "registry.db",
    )


def test_one_score_submitted_twice_at_once_is_added_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capsule(tmp_path)
    _meet_in(monkeypatch, score_submission, "find_config_for_score")

    results = _twice(lambda: _submit(capsule, tmp_path))

    assert [score.score_id for score in read_scores(capsule / SCORES_FILENAME)] == [_ID]
    assert sorted(result.idempotent_replay for result in results) == [False, True]


def test_a_sealed_capsules_stored_score_is_added_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seal_home(tmp_path / "nfhome", monkeypatch)
    trace = json.dumps({"span_digest": _SPAN}) + "\n"
    capsule = sealed_capsule(tmp_path / "runs" / "cap", {"trace.jsonl": trace})
    _meet_in(monkeypatch, score_submission, "find_config_for_score")

    results = _twice(lambda: _submit(capsule, tmp_path))

    assert [score.score_id for score in score_store.capsule_scores(capsule)] == [_ID]
    assert sorted(result.idempotent_replay for result in results) == [False, True]


def test_two_mlflow_imports_at_once_record_each_feedback_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capsule(tmp_path)
    client = FakeClient(
        assessment("a-2", False, overrides="a-1", at=1_700_000_001_000),
        assessment("a-1", True, valid=False),
    )
    _meet_in(monkeypatch, score_submission, "find_config_for_score")

    receipts = _twice(lambda: import_feedback(capsule, TRACE, client=client))

    scores = read_scores(capsule / SCORES_FILENAME)
    assert len(scores) == 2
    [effective] = effective_scores(scores)
    assert effective.supersedes is not None
    # The second import sees all of the first: nothing looks like a conflict to it.
    assert sorted(item.status for receipt in receipts for item in receipt.items) == [
        "already_imported", "already_imported", "imported", "imported",
    ]


def test_two_eval_archive_imports_at_once_import_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "log.eval", _members())
    capsule = tmp_path / "new-capsule"
    _meet_in(monkeypatch, inspect_eval_log, "read_log_bytes")

    results = _twice(lambda: inspect_eval_log.import_eval_archive(source, capsule))

    assert len(read_scores(capsule / SCORES_FILENAME)) == 1
    assert sum(isinstance(result, InspectLogError) for result in results) == 1, results


def test_two_import_inspect_commands_at_once_import_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = tmp_path / "new-capsule"
    _meet_in(monkeypatch, inspect_interop, "import_inspect_log")

    results = _twice(
        lambda: eval_interop.import_inspect_cmd(log=_INSPECT_LOG, capsule=capsule)
    )

    assert len(read_scores(capsule / SCORES_FILENAME)) == 7
    assert sum(isinstance(result, typer.BadParameter) for result in results) == 1, results
    assert sum(result is None for result in results) == 1, results


def test_a_submission_that_cannot_get_its_turn_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fcntl = pytest.importorskip("fcntl")
    capsule = _capsule(tmp_path)
    monkeypatch.setattr(score_store, "TURN_WAIT_S", 0.2)
    holder = os.open(capsule, os.O_RDONLY)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX)
        with pytest.raises(ScoresStreamBusyError):
            _submit(capsule, tmp_path)
    finally:
        os.close(holder)

    assert not (capsule / SCORES_FILENAME).exists()
    assert _submit(capsule, tmp_path).idempotent_replay is False


def test_a_filesystem_without_flock_still_takes_a_score(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fcntl = pytest.importorskip("fcntl")
    capsule = _capsule(tmp_path)

    def refused(descriptor: int, operation: int) -> None:
        raise OSError(9, "Bad file descriptor")  # NFS, for a directory opened to read

    monkeypatch.setattr(fcntl, "flock", refused)

    assert _submit(capsule, tmp_path).idempotent_replay is False
    assert len(read_scores(capsule / SCORES_FILENAME)) == 1
