"""p50/p95 request latency against the demo endpoint, with machine facts (experimental).

    python examples/ray-serve-capture/bench.py --label baseline
    nova capture --output-dir ./runs -- python examples/ray-serve-capture/bench.py --label captured

Run both on the same machine against the same server and compare. The number is a loopback
round trip to a synthetic endpoint: it is not model latency, and it applies to that machine only.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import time
from pathlib import Path

import httpx

DEFAULT_BASE_URL = "http://127.0.0.1:8100/v1"


def percentile(samples: list[float], q: float) -> float:
    """Nearest-rank percentile of a non-empty sample."""
    if not samples:
        raise ValueError("no samples")
    ordered = sorted(samples)
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


def main() -> int:
    parser = argparse.ArgumentParser(description="Demo endpoint latency")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--warmup", type=int, default=20)
    parser.add_argument("--label", default="unlabelled")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if not args.base_url.startswith(("http://127.0.0.1:", "http://localhost:")):
        parser.error("the benchmark talks to http://127.0.0.1 only")
    if not 1 <= args.requests <= 10_000 or not 0 <= args.warmup <= 1_000:
        parser.error("--requests must be 1..10000 and --warmup 0..1000")
    body = {"model": "synthetic-ok", "messages": [{"role": "user", "content": "bench"}]}
    samples: list[float] = []
    with httpx.Client(
        base_url=args.base_url.rstrip("/") + "/", timeout=10.0, trust_env=False
    ) as client:
        for index in range(args.warmup + args.requests):
            started = time.perf_counter()
            if index == args.warmup:
                first = started
            client.post("chat/completions", json=body).raise_for_status()
            if index >= args.warmup:
                samples.append((time.perf_counter() - started) * 1000)
    result = {
        "label": args.label,
        "requests": len(samples),
        "p50_ms": round(percentile(samples, 50), 3),
        "p95_ms": round(percentile(samples, 95), 3),
        # One request at a time: what this client got, not what the server can take.
        "requests_per_s": round(len(samples) / (time.perf_counter() - first), 1),
        "machine": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
        },
    }
    text = json.dumps(result, indent=2)
    print(text)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
