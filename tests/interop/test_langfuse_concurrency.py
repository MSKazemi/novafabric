"""The Langfuse export and score import when several callers work at once.

The receiver is a local stub. What a real server does with parallel exports is checked
by ``integrations/langfuse/live/check.py``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import threading
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from novafabric.eval import score_store, score_submission
from novafabric.eval.annotation_store import annotation_subject_digest
from novafabric.eval.scores import ScoreSource, read_scores
from novafabric.interop.langfuse_scores import (
    EvaluatorBinding,
    LangfuseScoreResult,
    import_langfuse_scores,
    map_langfuse_scores,
)
from novafabric.interop.otlp_delivery import DeliveryResult, ExportQueue, ExportQueueFullError

from .test_otlp_delivery import HOSTS, Stub, _capsule, _state, stub, waits  # noqa: F401 -- fixtures

REPO = Path(__file__).resolve().parents[2]
WORKERS = 8


@pytest.fixture(autouse=True)
def _home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def _together(count: int, action: Any) -> list[Any]:
    """Call ``action(number)`` from *count* threads that start at the same time."""
    start = threading.Barrier(count)
    results: list[Any] = [None] * count
    errors: list[BaseException] = []

    def run(number: int) -> None:
        try:
            start.wait(10)
            results[number] = action(number)
        except BaseException as exc:  # noqa: BLE001 -- shown by the assert below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(number,)) for number in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not errors, errors
    assert not any(thread.is_alive() for thread in threads), "a caller is stuck"
    return results


def _queue(tmp_path: Path, url: str, **kwargs: Any) -> ExportQueue:
    return ExportQueue(url, allowed_hosts=HOSTS, receipt_dir=tmp_path / "receipts", **kwargs)


def test_parallel_submits_never_pass_the_bound_of_the_queue(
    tmp_path: Path, stub: Stub  # noqa: F811
) -> None:
    pending = _queue(tmp_path, stub.url, max_pending=3)
    capsule = _capsule(tmp_path)

    def submit(_: int) -> bool:
        try:
            pending.submit(capsule)
        except ExportQueueFullError:
            return False
        return True

    taken = _together(WORKERS, submit)

    assert taken.count(True) == len(pending) == 3
    assert stub.bodies == []  # submitting sends nothing


def test_parallel_drains_send_each_capsule_once_and_keep_one_receipt_each(
    tmp_path: Path, stub: Stub  # noqa: F811
) -> None:
    pending = _queue(tmp_path, stub.url)
    capsules = [_capsule(tmp_path, f"capsule-{number}") for number in range(4 * WORKERS)]
    before = [_state(capsule) for capsule in capsules]
    for capsule in capsules:
        pending.submit(capsule)

    drained: list[list[DeliveryResult]] = _together(WORKERS, lambda _: pending.drain())

    results = [result for batch in drained for result in batch]
    assert sorted(result.capsule_dir for result in results) == sorted(capsules)
    assert {result.status for result in results} == {"accepted"}
    assert len(stub.bodies) == len(capsules)
    receipts = [json.loads(p.read_bytes()) for p in (tmp_path / "receipts").glob("*.json")]
    assert len({receipt["delivery_id"] for receipt in receipts}) == len(capsules)
    assert {receipt["outcome"] for receipt in receipts} == {"accepted"}
    assert [_state(capsule) for capsule in capsules] == before


# -- score import ---------------------------------------------------------------

SCORES = Path(__file__).parents[1] / "fixtures" / "langfuse-scores" / "langfuse-4.104.0-api-v3.json"


def _scored(tmp_path: Path) -> tuple[Path, LangfuseScoreResult]:
    """A capsule and three mapped scores of it."""
    capsule = tmp_path / "scored"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: 01HZY0000000000000000000AA\n", encoding="utf-8")
    record = next(
        r for r in json.loads(SCORES.read_text(encoding="utf-8"))["data"]
        if r["subject"]["kind"] == "trace" and r["dataType"] == "NUMERIC"
    )
    records = [{**record, "id": f"score-{number}"} for number in range(3)]
    result = map_langfuse_scores(
        json.dumps(records).encode(),
        subjects={("trace", record["subject"]["id"]): annotation_subject_digest(capsule)},
        evaluators={(record["name"], "API"): EvaluatorBinding(
            "made-up-check", "sha256:" + "c" * 64, source=ScoreSource.CODE)},
    )
    assert len(result.mapped) == 3
    return capsule, result


def test_two_imports_of_one_file_at_once_add_each_score_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, result = _scored(tmp_path)
    # Both importers meet between reading the log and appending to it, if both can get there.
    meet = threading.Barrier(2)
    real = score_submission.find_config_for_score

    def meeting(*args: Any, **kwargs: Any) -> Any:
        try:
            meet.wait(2)
        except threading.BrokenBarrierError:
            pass  # the other one waits its turn, which is what is wanted
        return real(*args, **kwargs)

    monkeypatch.setattr(score_submission, "find_config_for_score", meeting)

    imports = _together(2, lambda _: import_langfuse_scores(capsule, result))

    ids = [score.score_id for score in read_scores(capsule / "scores.jsonl")]
    assert len(ids) == len(set(ids)) == 3, ids
    assert sorted(item.status for items in imports for item in items) == (
        ["already_imported"] * 3 + ["imported"] * 3)


def test_an_import_that_cannot_get_its_turn_says_the_log_is_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fcntl = pytest.importorskip("fcntl")
    capsule, result = _scored(tmp_path)
    monkeypatch.setattr(score_store, "TURN_WAIT_S", 0.2)
    holder = os.open(capsule, os.O_RDONLY)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX)
        with pytest.raises(score_submission.ScoresStreamBusyError):
            import_langfuse_scores(capsule, result)
    finally:
        os.close(holder)

    assert not (capsule / "scores.jsonl").exists()
    assert [item.status for item in import_langfuse_scores(capsule, result)] == ["imported"] * 3


def test_a_filesystem_without_flock_still_takes_an_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fcntl = pytest.importorskip("fcntl")
    capsule, result = _scored(tmp_path)

    def refused(descriptor: int, operation: int) -> None:
        raise OSError(38, "Function not implemented")  # what an NFS or Lustre mount may answer

    monkeypatch.setattr(fcntl, "flock", refused)

    assert [item.status for item in import_langfuse_scores(capsule, result)] == ["imported"] * 3


# -- what the live check accepts as "arrived" ------------------------------------

TRACE_ID = "ab" * 16
SPANS = [
    {"spanId": "root", "traceId": TRACE_ID},
    {"spanId": "a", "traceId": TRACE_ID, "parentSpanId": "root"},
    {"spanId": "b", "traceId": TRACE_ID, "parentSpanId": "root"},
]


@pytest.fixture(scope="module")
def check() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "langfuse_live_check_arrival", REPO / "integrations/langfuse/live/check.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _rows() -> list[dict[str, Any]]:
    return [
        {"id": s["spanId"], "traceId": s["traceId"],
         "parentObservationId": s.get("parentSpanId")}
        for s in SPANS
    ]


def test_every_span_once_under_its_parent_is_arrived(check: ModuleType) -> None:
    check.compare_arrival(list(reversed(_rows())), SPANS)


@pytest.mark.parametrize(
    "change",
    [
        lambda rows: rows.pop(),  # one is missing
        lambda rows: rows.append(dict(rows[1])),  # one is there twice
        lambda rows: rows[2].update(id="c"),  # one of another run
        lambda rows: rows[2].update(traceId="cd" * 16),
        lambda rows: rows[2].update(parentObservationId="a"),
    ],
)
def test_a_wrong_arrival_is_refused(check: ModuleType, change: Any) -> None:
    rows = _rows()
    change(rows)
    with pytest.raises(AssertionError):
        check.compare_arrival(rows, SPANS)
