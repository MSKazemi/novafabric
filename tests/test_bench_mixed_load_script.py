"""``scripts/bench_mixed_load.py``: its checks find what they are there to find.

The load itself needs a machine of its own; here every check gets a planted fault. The
command line against real servers is ``--smoke`` (see docs/ops/mixed-load.md).
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_mixed_load.py"


def _bench() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_mixed_load", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _op(marker: str, outcome: str = "ok", run_id: str = "", kind: str = "new") -> tuple[str, Any]:
    return "otlp", {
        "kind": kind, "at": 0.0, "ms": 1.0, "outcome": outcome, "marker": marker, "id": run_id,
    }


def test_what_is_stored_as_told_has_no_failure() -> None:
    ops = [
        _op("a", run_id="1"),
        _op("a", run_id="1", kind="resend"),
        _op("b", "ok", kind="wrong-token"),
        _op("c", "busy"),
        _op("d", "unknown"),
        _op("e", "unknown"),
    ]

    failures, counts, ids = _bench().compare(ops, [("1", "a", []), ("2", "d", [])])

    assert failures == {}
    assert ids == {"1"}
    assert (counts["accepted"], counts["refused"], counts["stored"]) == (1, 2, 2)
    assert (counts["unknown_outcome"], counts["unknown_outcome_stored"]) == (2, 1)


@pytest.mark.parametrize(
    ("ops", "stored", "failure"),
    [
        ([_op("a", run_id="1")], [], "accepted but not stored"),
        ([_op("a", run_id="1")], [("1", "a", []), ("2", "a", [])], "stored more than once"),
        ([_op("a", "unknown")], [("1", "a", []), ("2", "a", [])], "stored more than once"),
        ([_op("a", run_id="1")], [("2", "a", [])], "stored under another id"),
        ([_op("a", run_id="1"), _op("a", run_id="2")], [("1", "a", [])], "two ids for one run"),
        ([_op("a", kind="wrong-token")], [("1", "a", [])], "refused but stored"),
        ([_op("a", "busy")], [("1", "a", [])], "refused but stored"),
        ([], [("1", "a", [])], "stored but never sent"),
        ([_op("", "wrong:200", kind="malformed")], [], "wrong answer"),
        ([_op("a", run_id="1")], [("1", "a", ["x"])], "stored run is damaged"),
    ],
)
def test_a_difference_between_told_and_stored_is_a_failure(
    ops: Any, stored: Any, failure: str
) -> None:
    failures, _, _ = _bench().compare(ops, stored)

    assert failure in failures


def _capsule(root: Path, records: int) -> Path:
    capsule = root / "run-1"
    capsule.mkdir()
    calls = "".join(json.dumps({"tool_call_id": str(n)}) + "\n" for n in range(records)).encode()
    (capsule / "tool-calls.jsonl").write_bytes(calls)
    manifest = {
        "run_id": "run-1",
        "capture_mode": "sdk-decorator",
        "command": ["@agent:mixed-load@wl-capture-0-1"],
        "evidence_digests": {
            "tool-calls.jsonl": {"sha256": "sha256:" + hashlib.sha256(calls).hexdigest()}
        },
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return capsule


def test_a_whole_capsule_is_read_with_its_marker(tmp_path: Path) -> None:
    bench = _bench()

    found = bench.inspect_capsule(str(_capsule(tmp_path, bench.TOOLS)))

    assert found == ("run-1", "wl-capture-0-1", [])


def test_a_capsule_that_lacks_a_record_is_a_problem(tmp_path: Path) -> None:
    bench = _bench()

    _, _, problems = bench.inspect_capsule(str(_capsule(tmp_path, bench.TOOLS - 1)))

    assert problems == [f"{bench.TOOLS - 1} of {bench.TOOLS} tool-calls"]


def test_a_changed_or_missing_file_is_a_problem(tmp_path: Path) -> None:
    bench = _bench()
    capsule = _capsule(tmp_path, bench.TOOLS)
    calls = capsule / "tool-calls.jsonl"

    calls.write_text(calls.read_text().replace('"0"', '"9"'))
    assert bench.inspect_capsule(str(capsule))[2] == ["tool-calls.jsonl differs from its digest"]
    calls.unlink()
    assert bench.inspect_capsule(str(capsule))[2] == ["unreadable: FileNotFoundError"]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({}, None),
        ({"manifest": None}, "no manifest"),
        ({"manifest": {"finished_at": None}}, "unfinished manifest"),
        ({"unparsed_lines": {"tool-calls.jsonl": 1}}, "a cut record"),
        ({"tool_calls": [1]}, "1 of 4 tool_calls"),
    ],
)
def test_a_reader_reports_a_half_written_run(change: dict[str, Any], problem: str | None) -> None:
    whole = {"manifest": {"finished_at": "2026-01-01T00:00:00Z"}, "tool_calls": [1, 2, 3, 4]}

    assert _bench().detail_problem(whole | change) == problem


def _event(marker: str, event_id: str) -> dict[str, Any]:
    return {"event_id": event_id, "payload": {"marker": marker}}


def test_a_second_copy_of_an_event_is_a_redelivery_not_a_second_event() -> None:
    told = [("spool", _op("a")[1]), ("spool", _op("b", "dropped")[1])]

    failures, counts = _bench().compare_spool(told, [_event("a", "1"), _event("a", "1")])

    assert failures == {}
    assert counts == {"written": 1, "dropped": 1, "stored": 1, "redelivered_copies": 1}


@pytest.mark.parametrize(
    ("outcome", "events", "failure"),
    [
        ("ok", [], "written but not stored"),
        ("ok", [_event("a", "1"), _event("a", "2")], "stored more than once"),
        ("dropped", [_event("a", "1")], "dropped but stored"),
        ("ok", [_event("a", "1"), _event("z", "2")], "stored but never written"),
    ],
)
def test_a_lost_or_doubled_spool_event_is_a_failure(
    outcome: str, events: list[dict[str, Any]], failure: str
) -> None:
    failures, _ = _bench().compare_spool([("spool", _op("a", outcome)[1])], events)

    assert list(failures) == [failure]


def test_the_refusal_statuses_are_not_errors_and_a_wrong_success_is_wrong() -> None:
    judge = _bench().judge

    assert [judge(s, (400,)) for s in (400, 429, 503, 0, 500, 200)] == [
        "ok", "busy", "busy", "unknown", "error:500", "wrong:200",
    ]


def _row(rate: float, **counts: int) -> dict[str, Any]:
    return {
        "attempted": 100, "per_second": rate, "wrong": 0, "errors": 0, "busy": 0, "dropped": 0,
    } | counts


def test_when_a_lane_gives() -> None:
    gives = _bench().gives

    assert gives(_row(10), None, 0.1) == []
    assert gives(_row(12), _row(10), 0.1) == []
    assert gives(_row(10.5), _row(10), 0.1) == [("no gain", "10/s to 10.5/s")]
    assert gives(_row(20, busy=3), _row(10), 0.1) == [("turned away", "3 of 100")]
    assert gives(_row(80), None, 0.1, offered=100) == [("behind its rate", "80/s of 100/s offered")]
    assert gives(_row(95), _row(95), 0.1, offered=100) == []


def test_the_first_bottleneck_is_the_first_step_and_its_most_telling_signal() -> None:
    bench = _bench()
    host = {
        "host_cpu_percent": 50.0,
        "pressure_percent": {},
        "groups": {"nova-serve": {"cores": 1.0, "peak_rss_mb": 1.0}},
    }
    steps = [
        {"clients": 1, "host": host, "gave": {}},
        {
            "clients": 2,
            "host": host,
            "gave": {"otlp": [("no gain", "x")], "upload": [("turned away", "3 of 9")]},
        },
        {"clients": 4, "host": host, "gave": {"capture": [("errors", "y")]}},
    ]

    first = bench.first_bottleneck(steps)

    assert (first["clients_per_lane"], first["lane"], first["signal"]) == (2, "upload", "turned away")
    assert first["also"] == ["otlp: no gain (x)"]
    assert bench.first_bottleneck(steps[:1]) is None


def test_only_new_work_that_ended_in_the_window_counts_for_the_rate() -> None:
    ops = [_op("a")[1], _op("b")[1] | {"ms": 3000.0}, _op("c", kind="resend")[1]]

    row = _bench().summarise(ops, 0.0, 2.0)

    assert (row["attempted"], row["n"], row["per_second"], row["p99_ms"]) == (3, 2, 0.5, 3000.0)


@pytest.mark.skipif(not Path("/proc/stat").exists(), reason="the script reads Linux's /proc")
def test_a_client_process_writes_events_that_are_all_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = _bench()
    monkeypatch.setenv("PYTHONPATH", str(SCRIPT.parents[1] / "src"))
    args = argparse.Namespace(
        smoke=False, levels=[1], seconds=1.0, repeats=1, after=1, min_gain=0.1, spool_rate=20.0,
        max_bytes=1 << 42, seed=1,
    )
    services = bench.Services(tmp_path, args)
    run = bench.Bench(tmp_path, args, services)
    run.run(("spool",))
    checks = bench.Correctness(tmp_path, args, services)
    checks.spool()

    counts = checks.counts["spool"]
    assert checks.failures == {}
    assert counts["written"] == counts["stored"] > 0
    assert [step["clients"] for step in run.steps] == [1]


def test_a_client_that_dies_ends_the_run_instead_of_being_left_out(tmp_path: Path) -> None:
    bench = _bench()
    pool = bench.ProcessClients(tmp_path / "clients.log")
    pool.add({"lane": "no-such-lane"}, bench.clean_env(tmp_path))
    begun = time.monotonic()
    try:
        with pytest.raises(bench.BenchError):
            pool.ready()
    finally:
        pool.stop()
    assert time.monotonic() - begun < 120


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--out", "x", "--levels", "2,1"],
        ["--out", "x", "--levels", "0"],
        ["--out", "x", "--seconds", "0"],
        ["--out", "x", "--backend", "mysql"],
    ],
)
def test_unusable_arguments_are_refused_before_anything_starts(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        _bench().main(argv)

    assert refused.value.code == 2


def test_a_directory_with_something_in_it_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "mine").write_text("kept")

    assert _bench().main(["--out", str(tmp_path), "--smoke"]) == 3
    assert [p.name for p in tmp_path.iterdir()] == ["mine"]
