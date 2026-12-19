"""Measure ``nova diff`` and ``GET /api/diff`` on two long synthetic runs (issue #270).

Writes two capsules of ``--calls`` model calls and ``--calls`` tool calls into a new
temporary directory, then times the diff engine, the API request and the run
request the dashboard's Diff tab makes, and prints one JSON object. Records are
small, so the numbers show how the cost grows with the NUMBER of calls, not with
the size of their content. Run one size per process: peak memory is the process's.

    python scripts/bench_diff_scale.py --calls 100000 --shape sparse

``--aligner-only`` times the call aligner alone on two runs whose sequences differ by
one dropped call (three repeated tool names, three repeated model requests), and
reports its peak memory; ``--exact`` lifts the alignment's work limit, which is what
the aligner cost before it was bounded; ``--trace-memory`` adds the alignment's own
peak allocation (``tracemalloc``, several times slower).

Shapes (1 pair in 100 differs in its response or result):

- ``sparse``: every call is distinct, the easy case for alignment;
- ``loop``: every tool call has the same name and arguments (a polling agent);
- ``churn``: no tool call's arguments are equal between the runs (a temp path or
  a timestamp in the arguments), three tool names;
- ``churn-drop``: ``churn``, and run B lacks the tool call in the middle, so the
  two tool sequences differ by one call.

Nothing here reads or writes a NovaFabric home: everything stays in the temporary
directory, which is removed at the end.
"""

from __future__ import annotations

import argparse
import gc
import json
import math
import resource
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

SHAPES = ("sparse", "loop", "churn", "churn-drop")
TOOL_NAMES = ("search", "read_file", "run_tests")
_TOKEN = "bench-token-0123456789abcdef"


def _model_call(i: int, side: str) -> dict[str, Any]:
    answer = f"answer {side}" if i % 100 == 50 else "answer"
    return {
        "model_call_id": f"MC-{i}",
        "parent_span_id": "root",
        "gen_ai.system": "openai",
        "gen_ai.request.model": "model-x",
        "gen_ai.request.messages": [{"role": "user", "content": f"step {i}"}],
        "gen_ai.response.choices": [{"index": 0, "message": {"content": answer}}],
    }


def _tool_call(i: int, side: str, shape: str) -> dict[str, Any]:
    arguments: dict[str, object]
    if shape == "loop":
        name, arguments = "poll", {"job": "one"}
    elif shape.startswith("churn"):
        name, arguments = TOOL_NAMES[i % len(TOOL_NAMES)], {"path": f"/tmp/{side}/{i}"}
    else:
        name, arguments = TOOL_NAMES[i % len(TOOL_NAMES)], {"n": i}
    return {
        "tool_call_id": f"TC-{i}",
        "tool_name": name,
        "arguments": arguments,
        "result": f"result {side}" if i % 100 == 50 else "result",
        "status": "success",
    }


def write_capsule(root: Path, run_id: str, side: str, calls: int, shape: str) -> Path:
    """One synthetic capsule with ``calls`` model calls and ``calls`` tool calls."""
    cap = root / run_id
    (cap / "outputs").mkdir(parents=True)
    (cap / "capsule.yaml").write_text(yaml.safe_dump({"run_id": run_id, "status": "success"}))
    (cap / "env.lock").write_text(yaml.safe_dump({"python": {"version": "3.12.3"}}))
    for filename, records in (
        ("model-calls.jsonl", (_model_call(i, side) for i in range(calls))),
        (
            "tool-calls.jsonl",
            (
                _tool_call(i, side, shape)
                for i in range(calls)
                if not (shape == "churn-drop" and side == "b" and i == calls // 2)
            ),
        ),
    ):
        with (cap / filename).open("w") as handle:
            for record in records:
                handle.write(json.dumps(record) + "\n")
    return cap


def _peak_rss_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)


def measure(root: Path, calls: int, shape: str, *, api: bool = True) -> dict[str, Any]:
    """Time the engine, then (``api``) the two requests the Diff tab makes."""
    from novafabric.diff._engine import DiffEngine  # noqa: PLC0415

    runs = root / "runs"
    cap_a = write_capsule(runs, "run-a", "a", calls, shape)
    cap_b = write_capsule(runs, "run-b", "b", calls, shape)
    out: dict[str, Any] = {"calls_per_stream": calls, "shape": shape}

    started = time.perf_counter()
    report = DiffEngine().compare(cap_a, cap_b)
    out["engine_seconds"] = round(time.perf_counter() - started, 3)
    out["model_call_pairs"] = len(report.model_call_pairs)
    out["tool_call_pairs"] = len(report.tool_call_pairs)
    out["approximate_alignment"] = report.approximate_alignment
    out["engine_peak_rss_mb"] = _peak_rss_mb()
    del report

    if api:
        from fastapi.testclient import TestClient  # noqa: PLC0415

        from novafabric.serve.app import create_app  # noqa: PLC0415

        # Measuring the cost of a comparison: the server's limits are out of the way.
        app = create_app(
            token=_TOKEN, capsule_dir=runs, db_path=root / "registry.db", static_dir=None,
            max_diff_calls=sys.maxsize, max_diff_bytes=sys.maxsize,
            max_diff_values=sys.maxsize, max_diff_depth=sys.maxsize,
            max_diff_manifest_bytes=sys.maxsize,
        )
        headers = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {_TOKEN}"}
        with TestClient(app) as client:
            for key, url in (
                ("diff", "/api/diff?run_a=run-a&run_b=run-b"),
                ("run", "/api/runs/run-a"),
            ):
                started = time.perf_counter()
                response = client.get(url, headers=headers)
                out[f"api_{key}_seconds"] = round(time.perf_counter() - started, 3)
                out[f"api_{key}_bytes"] = len(response.content)
                response.raise_for_status()
        out["peak_rss_mb"] = _peak_rss_mb()
    return out


def _aligner_inputs(calls: int) -> tuple[list[Any], list[Any], list[Any], list[Any]]:
    """Two tool streams and two model streams; run B lacks the call in the middle.

    No tool call has equal arguments on both sides, so the exact pass pairs none and
    the whole stream goes to the sequence pass; three names and three requests repeat.
    """
    def tools(side: str) -> list[Any]:
        return [
            {
                "tool_name": TOOL_NAMES[i % len(TOOL_NAMES)],
                "arguments": {"path": f"/tmp/{side}/{i}"},
            }
            for i in range(calls)
            if not (side == "b" and i == calls // 2)
        ]

    def models(side: str) -> list[Any]:
        return [
            {
                "parent_span_id": "root",
                "gen_ai.system": "openai",
                "gen_ai.request.model": "model-x",
                "gen_ai.request.messages": [{"role": "user", "content": f"request {i % 3}"}],
            }
            for i in range(calls)
            if not (side == "b" and i == calls // 2)
        ]

    return tools("a"), tools("b"), models("a"), models("b")


def _unpaired(pairs: list[Any]) -> tuple[int, int]:
    return (
        sum(1 for a, b in pairs if b is None and a is not None),
        sum(1 for a, b in pairs if a is None and b is not None),
    )


def measure_aligner(
    calls: int, *, exact: bool = False, trace_memory: bool = False
) -> dict[str, Any]:
    """Time the two aligners on streams that differ by one call, and report memory.

    ``exact`` lifts the work limit for the measurement (and restores it). Memory is
    ``align_rss_growth_mb``, how far the process's peak resident size grew while both
    aligners ran, and with ``trace_memory`` ``traced_peak_mb``, the largest allocation
    peak of either aligner (``tracemalloc`` slows the run several times over).
    """
    from novafabric.diff import _align  # noqa: PLC0415

    tool_a, tool_b, model_a, model_b = _aligner_inputs(calls)
    runs: tuple[tuple[str, Callable[[Callable[[], None] | None], list[Any]]], ...] = (
        ("tool", lambda cb: _align.align_tool_calls(tool_a, tool_b, on_approximate=cb)),
        ("model", lambda cb: _align.align_model_calls(model_a, model_b, on_approximate=cb)),
    )
    out: dict[str, Any] = {
        "calls_per_stream": calls, "mode": "exact" if exact else "bounded",
    }
    limit = _align.MAX_MATCH_WORK
    if exact:
        _align.MAX_MATCH_WORK = math.inf
    try:
        gc.collect()
        before = _peak_rss_mb()
        for name, align in runs:
            approximate: list[bool] = []
            started = time.perf_counter()
            pairs = align(lambda: approximate.append(True))
            out[f"{name}_seconds"] = round(time.perf_counter() - started, 3)
            out[f"{name}_pairs"] = len(pairs)
            out[f"{name}_approximate"] = bool(approximate)
            out[f"{name}_unpaired_a"], out[f"{name}_unpaired_b"] = _unpaired(pairs)
            del pairs
        out["align_rss_growth_mb"] = round(max(_peak_rss_mb() - before, 0.0), 1)
        if trace_memory:
            peaks = []
            for name, align in runs:
                gc.collect()
                tracemalloc.start()
                align(None)
                peaks.append(round(tracemalloc.get_traced_memory()[1] / 1_048_576, 1))
                tracemalloc.stop()
                out[f"{name}_traced_peak_mb"] = peaks[-1]
            out["traced_peak_mb"] = max(peaks)
    finally:
        _align.MAX_MATCH_WORK = limit
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure the run diff on long synthetic runs.")
    parser.add_argument("--calls", type=int, default=1000, help="calls per stream per run")
    parser.add_argument("--shape", choices=SHAPES, default="sparse")
    parser.add_argument("--engine-only", action="store_true", help="skip the two API requests")
    parser.add_argument(
        "--aligner-only", action="store_true",
        help="time the call aligner alone on streams that differ by one call",
    )
    parser.add_argument(
        "--exact", action="store_true",
        help="with --aligner-only: lift the alignment's work limit (the cost before it)",
    )
    parser.add_argument(
        "--trace-memory", action="store_true",
        help="with --aligner-only: also report the alignment's own peak allocation",
    )
    args = parser.parse_args(argv)
    if args.calls < 1:
        parser.error("--calls must be at least 1")
    if (args.exact or args.trace_memory) and not args.aligner_only:
        parser.error("--exact and --trace-memory need --aligner-only")
    if args.aligner_only:
        print(json.dumps(measure_aligner(
            args.calls, exact=args.exact, trace_memory=args.trace_memory)))
        return 0
    with tempfile.TemporaryDirectory(prefix="nova-diff-bench-") as tmp:
        result = measure(Path(tmp), args.calls, args.shape, api=not args.engine_only)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
