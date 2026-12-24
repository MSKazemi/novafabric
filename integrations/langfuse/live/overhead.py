#!/usr/bin/env python3
"""Measure what the export to a real, self-hosted Langfuse costs, and print two tables.

1. The export of one captured run with N model calls: to a local receiver that answers at
   once, which leaves NovaFabric's own share, and to Langfuse.
2. The same workload plain, with Langfuse's SDK, under ``nova capture``, and with both.

Every number is the median of ``--runs`` runs, with the lowest and highest. The model is a
stand-in that answers at once: with a real one the overhead is a smaller share of a run.
Needs what ``check.py`` needs, and starts and removes the same pinned Langfuse.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import signal
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from check import (
    ARRIVAL_TIMEOUT_S,
    COMPLETION,
    HERE,
    LANGFUSE_VERSION,
    MODEL,
    OPENAI_VERSION,
    SDK_VERSION,
    TOKENS,
    TRACES,
    Live,
    _Quiet,
    _refusal,
    _run,
    _serve,
    _until,
    expect,
)

Row = tuple[str, ...]


class InstantModel(_Quiet):
    def do_POST(self) -> None:  # noqa: N802 -- http.server's name
        self.read_body()
        self.answer(200, json.dumps({
            "id": "chatcmpl-overhead", "object": "chat.completion", "created": 0, "model": MODEL,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": COMPLETION}}],
            "usage": {"prompt_tokens": TOKENS[0], "completion_tokens": TOKENS[1],
                      "total_tokens": sum(TOKENS)},
        }).encode())


class InstantReceiver(_Quiet):
    def do_POST(self) -> None:  # noqa: N802
        self.read_body()
        self.answer(200, b"{}")


def spread(values: list[float], unit: float = 1.0, digits: int = 0) -> str:
    middle, low, high = (
        f"{value / unit:,.{digits}f}"
        for value in (statistics.median(values), min(values), max(values)))
    return f"{middle} ({low}–{high})"


# -- the export; this part runs in NovaFabric's environment ---------------------------


def time_export(endpoint: str, receipts: str, runs: str, capsule: str) -> None:
    """Print JSON: the seconds of each run, and this process's peak memory."""
    from send import headers

    from novafabric.interop.otlp_delivery import deliver_capsule
    from novafabric.interop.otlp_export import build_trace_request

    build, total, cpu = [], [], []
    request: dict[str, Any] = {}
    for _ in range(int(runs) + 1):
        began = time.perf_counter()
        request = build_trace_request(capsule)
        build.append(time.perf_counter() - began)
        began, busy = time.perf_counter(), time.process_time()
        result = deliver_capsule(capsule, endpoint, allowed_hosts=["127.0.0.1"],
                                 receipt_dir=receipts, headers=headers(), timeout_s=60)
        total.append(time.perf_counter() - began)
        cpu.append(time.process_time() - busy)
        if (result.status, result.attempts) != ("accepted", 1):
            raise RuntimeError(f"the export was {result.status} after {result.attempts} attempts")
    # The first run also imports and compiles, so it is not counted.
    print(json.dumps({
        "build": build[1:], "total": total[1:], "cpu": cpu[1:],
        "spans": len(request["resourceSpans"][0]["scopeSpans"][0]["spans"]),
        "bytes": len(json.dumps(request, separators=(",", ":"))),
        "peak_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}))


def capture(live: Live, calls: int, client: str, folder: Path, env: dict[str, str]) -> Path:
    """Capture the workload and return the capsule."""
    _run([live.nova, "capture", "--output-dir", str(folder), "--", live.python,
          str(HERE / "workload.py"), str(calls), client, str(live.work / "times.json")], env=env)
    (manifest,) = folder.glob("*/capsule.yaml")
    return manifest.parent


def exports(live: Live, sizes: list[int], runs: int, env: dict[str, str]) -> list[Row]:
    rows: list[Row] = []
    targets = (("local", _serve(InstantReceiver)), ("Langfuse", live.url))
    for calls in sizes:
        capsule = capture(live, calls, "plain", live.work / "capsules" / f"export-{calls}", env)
        for name, url in targets:
            found = json.loads(_run(
                [live.python, str(Path(__file__).resolve()), "--time-export", url + TRACES,
                 str(live.work / "receipts"), str(runs), str(capsule)],
                env={**live.env, "LANGFUSE_SECRET_KEY": live.secret_key,
                     "LANGFUSE_PROJECT_ID": live.project_id}))
            if found["spans"] <= calls:
                raise AssertionError(f"{found['spans']} spans for a run and {calls} calls")
            rows.append((f"{calls:,}", name, f"{found['bytes'] / 1024:,.0f}",
                         spread(found["build"], 1e-3), spread(found["total"], 1e-3),
                         spread(found["cpu"], 1e-3), f"{found['peak_kib'] / 1024:,.0f}"))
    return rows


# -- the workload ----------------------------------------------------------------------


def workloads(live: Live, calls: int, runs: int, env: dict[str, str]) -> list[Row]:
    times = live.work / "times.json"
    seen: dict[str, dict[str, list[float]]] = {}

    def plain(client: str) -> Callable[[int], None]:
        def action(_: int) -> None:
            _run([live.python, str(HERE / "workload.py"), str(calls), client, str(times)], env=env)
        return action

    def captured(client: str) -> Callable[[int], None]:
        def action(number: int) -> None:
            capsule = capture(
                live, calls, client, live.work / "capsules" / f"{client}-{number}", env)
            lines = (capsule / "model-calls.jsonl").read_text(encoding="utf-8").splitlines()
            if len(lines) < calls:
                raise AssertionError(f"{len(lines)} model calls captured of {calls}")
        return action

    modes = {"plain": plain("plain"), "Langfuse SDK": plain("langfuse"),
             "nova capture": captured("plain"), "both": captured("langfuse")}
    for number in range(runs + 1):
        order = list(modes)
        for name in order[number % 4:] + order[:number % 4]:  # so that none is always first
            used = resource.getrusage(resource.RUSAGE_CHILDREN)
            began = time.perf_counter()
            modes[name](number)
            wall = time.perf_counter() - began
            now = resource.getrusage(resource.RUSAGE_CHILDREN)
            if number == 0:
                continue  # the first run also fills the caches
            into = seen.setdefault(name, {"wall": [], "cpu": [], "call": []})
            into["wall"].append(wall)
            into["cpu"].append(now.ru_utime + now.ru_stime - used.ru_utime - used.ru_stime)
            into["call"].append(statistics.median(json.loads(times.read_text())))
    return [(name, spread(seen[name]["wall"], digits=2), spread(seen[name]["cpu"], digits=2),
             spread(seen[name]["call"], 1e-3, 2)) for name in modes]


def arrived(live: Live, calls: int) -> None:
    """Without this, an SDK that dropped its spans would look cheap."""
    def count() -> int:
        return len({row["id"] for row in live.observations() if row["name"] == "overhead-call"})

    _until(lambda: count() >= calls, ARRIVAL_TIMEOUT_S, f"the SDK's {calls} generations")
    expect(count(), calls, "generations of Langfuse's SDK")


# ----------------------------------------------------------------------------------------


def table(head: Row, rows: list[Row]) -> str:
    lines = [head, tuple("---" for _ in head), *rows]
    return "\n".join(f"| {' | '.join(line)} |" for line in lines)


def machine() -> str:
    model = next((line.partition(":")[2].strip()
                  for line in Path("/proc/cpuinfo").read_text().splitlines()
                  if line.startswith("model name")), platform.machine())
    memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    return (f"{model}, {os.cpu_count()} CPUs, {memory:.0f} GiB, Linux {platform.release()}, "
            f"Python {platform.python_version()}, load {os.getloadavg()[0]:.1f} at the start")


def measure(live: Live, sizes: list[int], calls: int, runs: int) -> str:
    for name in ("home", "nova-home", "receipts", "capsules"):
        (live.work / name).mkdir()
    _run([live.nova, "seal", "init"], env=live.env)
    env = {**live.env, "NOVA_LIVE_MODEL_URL": _serve(InstantModel),
           "LANGFUSE_BASE_URL": live.url, "LANGFUSE_PUBLIC_KEY": live.public_key,
           "LANGFUSE_SECRET_KEY": live.secret_key}
    load = machine()
    print("... the workload", flush=True)
    second = workloads(live, calls, runs, env)
    arrived(live, 2 * (runs + 1) * calls)
    print("... the export", flush=True)
    first = exports(live, sizes, runs, env)
    version = _run([live.python, "-c", "import novafabric; print(novafabric.__version__)"],
                   env=live.env).strip()
    return "\n\n".join((
        f"NovaFabric {version}, Langfuse {LANGFUSE_VERSION} on the same machine, its Python SDK "
        f"{SDK_VERSION}, openai {OPENAI_VERSION}. {load}. Median of {runs} runs (lowest–highest); "
        "no random input.",
        table(("Calls in the run", "Receiver", "Request, KiB", "Build only, ms",
               "Whole delivery, ms", "CPU of the delivery, ms", "Peak memory, MiB"), first),
        table((f"Workload of {calls} calls", "Wall time, s", "CPU time, s", "One call, ms"),
              second)))


def main() -> int:
    if sys.argv[1:2] == ["--time-export"]:
        time_export(*sys.argv[2:])
        return 0
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--work", type=Path, default=Path.home() / "nova-langfuse-overhead",
                        help="new or empty folder for everything this writes")
    parser.add_argument("--nova-wheel", help="wheel to test; default: built from this checkout")
    parser.add_argument("--runs", type=int, default=9, help="counted runs of each measurement")
    parser.add_argument("--sizes", type=int, nargs="+", default=[10, 100, 1000],
                        help="model calls in the exported runs")
    parser.add_argument("--calls", type=int, default=50, help="model calls of the workload")
    args = parser.parse_args()
    work = args.work.resolve()
    if work.exists() and any(work.iterdir()):
        parser.error(f"{work} is not empty; choose another --work")
    if refusal := _refusal():
        parser.error(refusal)
    work.mkdir(parents=True, exist_ok=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # a `kill` also removes the containers

    live = Live(work)
    try:
        print("... install", flush=True)
        live.install(args.nova_wheel)
        # One environment for all four, so that they differ in nothing else.
        _run([live.python, "-m", "pip", "install", "--quiet", f"langfuse=={SDK_VERSION}"])
        live.configure()
        print("... start Langfuse", flush=True)
        live.start()
        report = measure(live, args.sizes, args.calls, args.runs)
    except (AssertionError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"FAIL: {type(exc).__name__}: {exc}\neverything is in {work}")
        return 1
    finally:
        live.stop()
    (work / "overhead.md").write_text(report + "\n", encoding="utf-8")
    print(f"\n{report}\n\nPASS: also in {work / 'overhead.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
