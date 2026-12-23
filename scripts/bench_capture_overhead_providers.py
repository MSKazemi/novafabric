"""Measure what ``nova capture`` adds to OpenAI-compatible and Gemini SDK calls.

Each pair runs one SDK workload twice against a deterministic loopback provider: once
plain (the no-capture control) and once under ``nova capture``. The order inside a pair
alternates, so slow drift of the machine does not land on one arm. Prints one JSON object.

    python scripts/bench_capture_overhead_providers.py
    python scripts/bench_capture_overhead_providers.py --system gemini --pairs 50 --out g.json

Two times are reported, each as the median and spread of the per-pair difference
(capture minus control):

* ``process_ms``: the whole process, so interpreter and hook start-up are in it;
* ``call_loop_ms``: the SDK calls only, timed inside the workload. ``added_per_call_ms``
  is the median difference divided by the number of calls.

A run is counted only if the provider got exactly the expected requests, the workload saw
the same replies in both arms and the capture arm wrote one capsule with one record per
call. Anything else stops the measurement with an error.

The provider answers in about a millisecond with small synthetic payloads, so a ratio to
the control says nothing about a real model call; only the differences in milliseconds are
reported. No vendor API is called. One run describes one machine, not a guarantee.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import sysconfig
import tempfile
import time
from importlib import metadata
from pathlib import Path
from typing import Any

# The provider and the workloads are the ones the conformance tests pin.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from _loopback_provider import (  # type: ignore[import-not-found]  # noqa: E402
    GEMINI_AGENT_SOURCE,
    GEMINI_LOOPBACK_REGISTRY,
    OPENAI_AGENT_SOURCE,
    LoopbackProvider,
    load_exchanges,
)

#: One round per system: (operation, pinned exchange). No retry or error exchange: an
#: SDK's back-off sleep would be far larger than what is being measured.
_ROUNDS = {
    "openai-compatible": (("chat", "chat"), ("stream", "stream"), ("tool", "tool_call")),
    "gemini": (("generate", "generate"), ("stream", "stream"), ("tool", "function_call")),
}
_AGENTS = {"openai-compatible": OPENAI_AGENT_SOURCE, "gemini": GEMINI_AGENT_SOURCE}
_SDKS = {"openai-compatible": "openai", "gemini": "google-genai"}
SYSTEMS = tuple(_ROUNDS)
_DROPPED = ("NOVA_", "NOVAFABRIC_", "OPENAI_", "GOOGLE_", "GEMINI_")
_TIMEOUT = 300


def _timed_agent(source: str) -> str:
    """*source* with its call loop timed; the time is the last entry of the output."""
    timed = source.replace(
        "\nfor step in PLAN:", "\nimport time\nSTARTED = time.perf_counter()\nfor step in PLAN:"
    ).replace("\nfinish()\n", "\nOUT.append(time.perf_counter() - STARTED)\nfinish()\n")
    if timed.count("STARTED") != 2:
        raise RuntimeError("the workload source no longer has the loop this script times")
    return timed


def _nova_command() -> list[str]:
    """The ``nova`` installed beside this interpreter, which also runs the control."""
    beside = Path(sysconfig.get_path("scripts")) / "nova"
    found = str(beside) if beside.is_file() else shutil.which("nova")
    if found is None:
        raise RuntimeError("`nova` not found beside this interpreter or on PATH")
    return [found]


def _environment(root: Path) -> dict[str, str]:
    """The caller's environment without NovaFabric, SDK or proxy settings, homed in *root*."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(_DROPPED)
        and not k.lower().endswith("_proxy")
        and k not in ("FORCE_COLOR", "COLORTERM")
    }
    for name in ("HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "NOVAFABRIC_HOME"):
        env[name] = str(root / name.lower())
        Path(env[name]).mkdir()
    env["NO_PROXY"] = "127.0.0.1,localhost"
    return env


def _run_once(
    command: list[str], env: dict[str, str], cwd: Path, provider: LoopbackProvider,
    exchanges: list[dict[str, Any]],
) -> tuple[float, float, list[Any]]:
    """Run the workload once; return (process seconds, call-loop seconds, replies)."""
    provider.queue(exchanges)
    out = Path(env["AGENT_OUT"])
    out.unlink(missing_ok=True)
    started = time.perf_counter()
    done = subprocess.run(
        command, env=env, cwd=cwd, capture_output=True, text=True, timeout=_TIMEOUT, check=False
    )
    elapsed = time.perf_counter() - started
    if done.returncode != 0:
        raise RuntimeError(f"the workload exited {done.returncode}: {done.stderr[-2000:]}")
    if len(provider.requests) != len(exchanges):
        raise RuntimeError(
            f"the provider got {len(provider.requests)} requests, expected {len(exchanges)}"
        )
    if Path(env["AGENT_OUTSIDE"]).exists():
        raise RuntimeError("the workload tried to reach a host that is not loopback")
    *replies, loop = json.loads(out.read_text(encoding="utf-8"))
    return elapsed, float(loop), replies


def _check_capsule(runs: Path, calls: int) -> None:
    capsules = [p.parent for p in runs.glob("*/capsule.yaml")]
    if len(capsules) != 1:
        raise RuntimeError(f"the capture arm wrote {len(capsules)} capsules, expected 1")
    records = capsules[0] / "model-calls.jsonl"
    count = len(records.read_text(encoding="utf-8").splitlines()) if records.is_file() else 0
    if count != calls:
        raise RuntimeError(f"the capsule holds {count} model-call records, expected {calls}")


def _summary(control: list[float], capture: list[float]) -> dict[str, float]:
    """Milliseconds: each arm's median and the spread of the paired differences."""
    added = sorted((b - a) * 1000 for a, b in zip(control, capture, strict=True))
    return {
        "control_median": round(statistics.median(control) * 1000, 3),
        "capture_median": round(statistics.median(capture) * 1000, 3),
        "added_median": round(statistics.median(added), 3),
        # Nearest rank: with few pairs this is the largest difference, not an estimate.
        "added_p95": round(added[-(-95 * len(added) // 100) - 1], 3),
        "added_min": round(added[0], 3),
        "added_max": round(added[-1], 3),
    }


def measure(
    system: str, pairs: int = 30, warmup: int = 2, rounds: int = 5,
    nova: list[str] | None = None,
) -> dict[str, Any]:
    """*pairs* control/capture pairs of *system*'s workload, after *warmup* discarded ones."""
    if system not in _ROUNDS:
        raise ValueError(f"unknown system {system!r}; use one of {SYSTEMS}")
    if pairs < 1 or rounds < 1 or warmup < 0:
        raise ValueError("pairs and rounds must be at least 1, warmup at least 0")
    nova = nova or _nova_command()
    known = load_exchanges(system)
    plan = [{"op": op, "prompt": op} for op, _ in _ROUNDS[system]] * rounds
    exchanges = [known[name] for _, name in _ROUNDS[system]] * rounds
    calls = len(exchanges)
    process: dict[str, list[float]] = {"control": [], "capture": []}
    loop: dict[str, list[float]] = {"control": [], "capture": []}

    with tempfile.TemporaryDirectory(prefix="nova-overhead-") as tmp, LoopbackProvider() as server:
        root = Path(tmp)
        agent = root / "agent.py"
        agent.write_text(_timed_agent(_AGENTS[system]), encoding="utf-8")
        env = _environment(root)
        env.update(
            PROVIDER_URL=server.base_url,
            # Two pieces, so no scanner reads the fake key as a real one.
            PROVIDER_API_KEY="AIza" + "FxNotARealKey0000000000000000000000",
            AGENT_PLAN=json.dumps(plan),
            AGENT_OUT=str(root / "out.json"),
            AGENT_OUTSIDE=str(root / "outside.log"),
        )
        if system == "gemini":
            # A loopback base_url is not a registry host, so without this nothing is recorded.
            registry = root / "url_registry.yaml"
            registry.write_text(GEMINI_LOOPBACK_REGISTRY, encoding="utf-8")
            env["NOVAFABRIC_URL_REGISTRY"] = str(registry)

        for index in range(warmup + pairs):
            runs = root / "runs"
            commands = {
                "control": [sys.executable, str(agent)],
                "capture": [
                    *nova, "capture", "--output-dir", str(runs), sys.executable, str(agent)
                ],
            }
            order = ("control", "capture") if index % 2 == 0 else ("capture", "control")
            seen: dict[str, list[Any]] = {}
            for arm in order:
                elapsed, calling, seen[arm] = _run_once(
                    commands[arm], env, root, server, exchanges
                )
                if index >= warmup:
                    process[arm].append(elapsed)
                    loop[arm].append(calling)
            if seen["control"] != seen["capture"]:
                raise RuntimeError("the workload saw different replies under capture")
            _check_capsule(runs, calls)
            shutil.rmtree(runs)  # so that a later pair cannot pass on this pair's capsule

    call_loop = _summary(loop["control"], loop["capture"])
    return {
        "system": system,
        "pairs": pairs,
        "warmup": warmup,
        "calls_per_run": calls,
        "process_ms": _summary(process["control"], process["capture"]),
        "call_loop_ms": call_loop,
        "added_per_call_ms": round(call_loop["added_median"] / calls, 3),
        "samples_s": {"process": process, "call_loop": loop},
        "versions": {
            name: metadata.version(name) for name in ("novafabric", _SDKS[system])
        },
        "python": platform.python_version(),
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--system", choices=(*SYSTEMS, "all"), default="all")
    parser.add_argument("--pairs", type=int, default=30, help="measured pairs (default: 30)")
    parser.add_argument("--warmup", type=int, default=2, help="discarded pairs (default: 2)")
    parser.add_argument(
        "--rounds", type=int, default=5,
        help="chat, stream and tool call repeated this often per run (default: 5)",
    )
    parser.add_argument("--out", type=Path, help="also write the JSON to this file")
    args = parser.parse_args(argv)
    if args.pairs < 1 or args.rounds < 1 or args.warmup < 0:
        parser.error("--pairs and --rounds must be at least 1, --warmup at least 0")

    systems = SYSTEMS if args.system == "all" else (args.system,)
    report = json.dumps(
        {"results": [measure(s, args.pairs, args.warmup, args.rounds) for s in systems]},
        indent=2,
    )
    if args.out:
        args.out.write_text(report + "\n", encoding="utf-8")
    sys.stdout.write(report + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
