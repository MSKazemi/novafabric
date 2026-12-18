"""Measure ``nova diff`` and ``GET /api/diff`` on two long synthetic runs (issue #270).

Writes two capsules of ``--calls`` model calls and ``--calls`` tool calls into a new
temporary directory, then times the diff engine, the API request and the run
request the dashboard's Diff tab makes, and prints one JSON object. Records are
small, so the numbers show how the cost grows with the NUMBER of calls, not with
the size of their content. Run one size per process: peak memory is the process's.

    python scripts/bench_diff_scale.py --calls 100000 --shape sparse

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
import json
import resource
import sys
import tempfile
import time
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure the run diff on long synthetic runs.")
    parser.add_argument("--calls", type=int, default=1000, help="calls per stream per run")
    parser.add_argument("--shape", choices=SHAPES, default="sparse")
    parser.add_argument("--engine-only", action="store_true", help="skip the two API requests")
    args = parser.parse_args(argv)
    if args.calls < 1:
        parser.error("--calls must be at least 1")
    with tempfile.TemporaryDirectory(prefix="nova-diff-bench-") as tmp:
        result = measure(Path(tmp), args.calls, args.shape, api=not args.engine_only)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
