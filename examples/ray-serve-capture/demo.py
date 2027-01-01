"""The whole Ray Serve demo on one machine, with a latency comparison (experimental).

    pip install novafabric "ray[serve]==2.61.0"
    python examples/ray-serve-capture/demo.py --out ./ray-demo

It starts ``server.py``, captures ``client.py`` with ``nova capture``, checks the capsule and the
per-request receipts, crashes a replica, and then measures the same request without capture, with
``nova capture`` on the client, and with receipts in the replica. Loopback only: no API key, no GPU
and no internet access. The endpoint is synthetic; no model is run.

Exit codes: 0 every check passed, 1 one did not, 77 Ray Serve is not installed.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import signal
import statistics
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import Any

import httpx
import yaml

from novafabric import _bounded_yaml
from novafabric.evidence.ray_serve_join import join_serve_evidence

HERE = Path(__file__).resolve().parent
FACET = "io.novafabric.ray_serve"
WIRE_RESPONSE = "io.novafabric.wire.response"
#: Passed to ``nova capture --masker``: the client's capsule keeps no request or response text.
MASKER = "content_mask:MaskContent"
#: What the client sends as its prompt (``client.request_body``): it must not be in a receipt.
PROMPT = b"synthetic demo question"
#: How every synthetic answer starts (``synthetic.completion``).
ANSWER = b"synthetic answer"
NOVA = [sys.executable, "-m", "novafabric.cli.main"]
START_SECONDS = 180.0
#: The request that asks whether the server is up: not one of those counted.
START_ID = "start"
MODES = ("no capture", "nova capture on the client", "receipts in the replica")

Receipt = dict[str, Any]


class Checks:
    """Prints each check and remembers whether one failed."""

    def __init__(self) -> None:
        self.results: list[dict[str, Any]] = []

    def __call__(self, name: str, ok: bool, detail: object = "") -> None:
        self.results.append({"check": name, "ok": bool(ok), "detail": str(detail)})
        note = "" if detail == "" else f": {detail}"
        print(f"{'ok  ' if ok else 'FAIL'} {name}{note}", flush=True)

    @property
    def passed(self) -> bool:
        return bool(self.results) and all(r["ok"] for r in self.results)


def wait_for(what: Callable[[], Any], seconds: float) -> Any:
    """What *what* returns, once it is true or the time is up."""
    deadline = time.monotonic() + seconds
    while not (found := what()) and time.monotonic() < deadline:
        time.sleep(0.2)
    return found


def read_receipts(store: Path, seen: dict[Path, Receipt]) -> list[Receipt]:
    """The finished receipts of *store*: their Ray Serve facts and how the request ended.

    *seen* keeps those already read: the demo polls, and shares the CPU with the server.
    """
    for path in sorted(store.glob("*/capsule.yaml")):
        if path in seen:
            continue
        try:
            manifest = _bounded_yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue  # being replaced
        if not isinstance(manifest, dict) or FACET not in manifest.get("extensions", {}):
            continue
        facts = manifest["extensions"][FACET]
        reason = (manifest.get("metadata") or {}).get("partial_reason")
        seen[path] = {"status": manifest["status"], "reason": reason, **facts}
    return [r for r in seen.values() if r["request_id"] != START_ID]


def nearest_rank(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


def receipt_costs(store: Path) -> dict[str, float]:
    """What the receipts of *store* take on disk, how late they were, and repeated ids.

    The delay is from the end of a request (``finished_at``) to the last write of its manifest,
    so it means something only where the replica and this reader share a clock. The requests the
    demo itself repeats with one id (while it waits for a server) are not counted as repeats.
    """
    sizes: list[float] = []
    disk: list[float] = []
    late: list[float] = []
    ids: Counter[str] = Counter()
    unfinished = 0
    for capsule in (p for p in store.iterdir() if p.is_dir()):
        path = capsule / "capsule.yaml"
        if not path.is_file():
            unfinished += 1  # a replica that was killed can leave one
            continue
        manifest = _bounded_yaml.safe_load(path.read_text(encoding="utf-8"))
        if FACET not in manifest.get("extensions", {}):
            continue
        files = [p.stat() for p in capsule.rglob("*") if p.is_file()]
        sizes.append(sum(f.st_size for f in files))
        disk.append(sum(f.st_blocks * 512 for f in files))
        ended = datetime.strptime(manifest["finished_at"], "%Y-%m-%dT%H:%M:%S.%fZ")
        late.append((path.stat().st_mtime - ended.replace(tzinfo=timezone.utc).timestamp()) * 1000)
        ids[manifest["extensions"][FACET]["request_id"]] += 1
    costs: dict[str, float] = {"receipts": len(sizes), "unfinished": unfinished}
    if not sizes:
        return costs
    repeated = [i for i, n in ids.items() if n > 1 and i not in ("unknown", START_ID)]
    return costs | {
        "bytes_p50": nearest_rank(sizes, 50),
        "disk_bytes_p50": nearest_rank(disk, 50),
        "delay_ms_p50": round(nearest_rank(late, 50), 1),
        "delay_ms_p95": round(nearest_rank(late, 95), 1),
        "delay_ms_max": round(max(late), 1),
        "ids_with_several_receipts": len([i for i in repeated if i != "after-restart"]),
    }


def response_ids(capsule: Path) -> list[str]:
    """The ``X-Request-ID`` of each answer that the client's capsule recorded."""
    ids = []
    for line in (capsule / "model-calls.jsonl").read_text(encoding="utf-8").splitlines():
        extensions = json.loads(line).get("extensions") or {}
        headers = (extensions.get(WIRE_RESPONSE) or {}).get("headers") or []
        ids += [value for name, value in headers if name == "x-request-id"]
    return ids


def compare(samples: dict[str, list[dict[str, float]]]) -> str:
    """A table of the p50 and p95 of each mode: the median over its repeats, and their range."""
    lines = [
        "| Mode | Repeats | p50 ms | p95 ms | p50 against no capture |",
        "|---|---|---|---|---|",
    ]
    base = statistics.median(r["p50_ms"] for r in samples[MODES[0]])
    for mode, repeats in samples.items():
        cells = []
        for q in ("p50_ms", "p95_ms"):
            values = [r[q] for r in repeats]
            middle = statistics.median(values)
            cells.append(f"{middle:.2f} ({min(values):.2f} to {max(values):.2f})")
        change = statistics.median(r["p50_ms"] for r in repeats) - base
        against = "" if mode == MODES[0] else f"{change:+.2f} ms ({change / base:+.0%})"
        lines.append(f"| {mode} | {len(repeats)} | {cells[0]} | {cells[1]} | {against} |")
    return "\n".join(lines)


class Demo:
    def __init__(self, out: Path, port: int) -> None:
        self.out, self.port = out, port
        self.root = f"http://127.0.0.1:{port}"
        self.receipts = out / "receipts"
        self.seen: dict[Path, Receipt] = {}
        home = out / "home"
        for folder in (self.receipts, home):
            folder.mkdir(parents=True)
        dropped = ("NOVA", "XDG_", "RAY_")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(dropped)} | {
            "HOME": str(home),
            "NOVAFABRIC_HOME": str(home / "nova"),
            "NOVAFABRIC_URL_REGISTRY": str(out / "registry.yaml"),
            "RAY_USAGE_STATS_ENABLED": "0",
            "PYTHONPATH": str(HERE),  # where nova capture finds the demo's masker
        }
        self.check = Checks()

    def run(self, *command: object) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(c) for c in command], env=self.env, cwd=self.out, capture_output=True,
            text=True, timeout=600, check=False,
        )

    def ask(self, path: str, model: str, request_id: str | None = None) -> int:
        """The status of one request, 0 when the connection failed."""
        headers = {} if request_id is None else {"X-Request-ID": request_id}
        body = {"model": model, "messages": [{"role": "user", "content": PROMPT.decode()}]}
        try:
            return httpx.post(
                f"{self.root}{path}/chat/completions", json=body, headers=headers, timeout=10.0,
                trust_env=False,
            ).status_code
        except httpx.HTTPError:
            return 0

    def read(self) -> list[Receipt]:
        return read_receipts(self.receipts, self.seen)

    def started(self) -> bool:
        self.read()
        return any(r["request_id"] == START_ID for r in self.seen.values())

    def with_id(self, prefix: str) -> list[Receipt]:
        return [r for r in self.read() if r["request_id"].startswith(prefix)]

    # ---- the steps --------------------------------------------------------------------

    def client_scenarios(self) -> None:
        runs = self.out / "runs"
        done = self.run(
            *NOVA, "capture", "--output-dir", runs, "--masker", MASKER, "--",
            sys.executable, HERE / "client.py", "--base-url", f"{self.root}/receipts/v1",
        )
        print(done.stdout)
        self.check("client under nova capture", done.returncode == 0, f"exit {done.returncode}")
        capsules = [p.parent for p in runs.glob("*/capsule.yaml")]
        self.check("one capsule of the client", len(capsules) == 1, len(capsules))
        if len(capsules) != 1:
            print(done.stderr[-3000:])
            return
        (capsule,) = capsules
        calls = (capsule / "model-calls.jsonl").read_text(encoding="utf-8").splitlines()
        self.check("one call per scenario, none counted twice", len(calls) == 5, len(calls))
        self.check("redaction proof", (capsule / "redaction-proof.json").is_file())
        holding = [p.name for p in capsule.rglob("*") if p.is_file()
                   and any(text in p.read_bytes() for text in (PROMPT, ANSWER))]
        self.check("the client's capsule holds no request or response text", not holding,
                   len(holding))
        for name, command in {
            "nova validate": ("validate", capsule),
            "nova replay --mode forensic": ("replay", capsule, "--mode", "forensic"),
        }.items():
            done = self.run(*NOVA, *command)
            self.check(name, done.returncode == 0, f"exit {done.returncode}")
            if done.returncode:
                print(done.stdout[-1500:], done.stderr[-1500:])

        wait_for(lambda: len(self.read()) >= 5, 60)
        found = self.read()
        for r in found:
            print(f"     receipt: {r['status']} {r['reason'] or ''} ({r['outcome_scope']})")
        ended = Counter((r["status"], r["outcome_scope"]) for r in found)
        self.check("one receipt per request", len(found) == 5, len(found))
        self.check("the full stream ended", ended["success", "stream_end"] == 1)
        self.check("the closed stream and the timeout are partial",
                   sum(n for (status, _), n in ended.items() if status == "partial") == 2)
        # An id that both sides saw: a correlation (the client can choose it), not proof.
        ids = response_ids(capsule)
        known = {r["request_id"] for r in found}
        self.check("client calls with a receipt of the same X-Request-ID",
                   len(ids) >= 3 and set(ids) <= known, f"{len(set(ids) & known)} of {len(ids)}")
        report = join_serve_evidence([capsule], [p for p in self.receipts.iterdir() if p.is_dir()])
        correlated = [j.request_id for j in report.joins if j.outcome == "correlated"]
        self.check("the join report correlates each of them with one receipt",
                   sorted(correlated) == sorted(ids) and not report.rejected,
                   f"{len(correlated)} of {len(ids)}")

    def routing(self) -> None:
        with ThreadPoolExecutor(20) as pool:
            codes = list(pool.map(
                lambda n: self.ask("/receipts/v1", "synthetic-ok", f"many-{n}"), range(40)
            ))
        self.check("40 requests, 20 at a time", codes == [200] * 40, dict(Counter(codes)))
        wait_for(lambda: len(self.with_id("many-")) >= 40, 60)
        found = self.with_id("many-")
        own = {r["request_id"] for r in found}
        self.check("each has its own receipt", len(own) == len(found) == 40, len(found))
        replicas = Counter(r["replica_id"] for r in found)
        self.check("receipts name the replica that answered",
                   len(replicas) == 2 and "unknown" not in replicas, dict(replicas))

    def crash_and_retry(self) -> None:
        before = {r["replica_id"] for r in self.read()}
        first = self.ask("/receipts/v1", "synthetic-crash", "retry-1")
        self.check("a replica that dies gives an error", first != 200, first)
        second = wait_for(
            lambda: self.ask("/receipts/v1", "synthetic-ok", "retry-1") == 200, 60
        )
        self.check("the client's retry with the same id is answered", second)
        wait_for(lambda: self.with_id("retry-1"), 30)
        found = self.with_id("retry-1")
        # The attempt that died wrote nothing: receipts are a lower bound.
        self.check("one receipt: the attempt that answered",
                   [r["status"] for r in found] == ["success"], [r["status"] for r in found])

        def new_replica() -> bool:
            self.ask("/receipts/v1", "synthetic-ok", "after-restart")
            return any(r["replica_id"] not in before for r in self.with_id("after-restart"))

        self.check("after the restart, receipts name a new replica", wait_for(new_replica, 90))

    def no_payload(self) -> None:
        holding = [p for p in self.receipts.rglob("*") if p.is_file() and PROMPT in p.read_bytes()]
        self.check("no receipt holds the prompt", not holding, len(holding))

    def latency(self, repeats: int, requests: int) -> dict[str, list[dict[str, float]]]:
        """Each mode once per repeat, in a rotated order, so that drift does not favour one."""
        samples: dict[str, list[dict[str, float]]] = {mode: [] for mode in MODES}
        runs = self.out / "bench-runs"
        capture = [*NOVA, "capture", "--output-dir", runs, "--masker", MASKER, "--"]
        written = 0
        for n in range(repeats):
            for mode in MODES[n % 3:] + MODES[:n % 3]:
                result = self.out / "bench.json"
                result.unlink(missing_ok=True)
                in_replica = mode == MODES[2]
                command: list[object] = [
                    sys.executable, HERE / "bench.py", "--requests", requests, "--label", mode,
                    "--base-url", f"{self.root}{'/receipts' if in_replica else ''}/v1",
                    "--out", result,
                ]
                if mode == MODES[1]:
                    command = [*capture, *command]
                before = len(list(self.receipts.iterdir())) if in_replica else 0
                done = self.run(*command)
                if done.returncode or not result.is_file():
                    self.check(f"latency, {mode}", False, done.stderr[-1500:])
                    return {}
                samples[mode].append(json.loads(result.read_text(encoding="utf-8")))
                if in_replica:  # let the writer finish, so the next mode does not share the CPU
                    count = -1
                    while (now := len(list(self.receipts.iterdir()))) != count:
                        count = now
                        time.sleep(1.0)
                    written += count - before
        sent = repeats * (requests + 20)  # bench.py sends 20 to warm up
        print(f"\nreceipts kept during the measurement: {written} of {sent} requests "
              "(a full queue drops them)")
        return samples

    def stop(self, server: subprocess.Popen[bytes]) -> None:
        """Receipts of the last requests are written before a replica is stopped."""
        for n in range(10):
            self.ask("/receipts/v1", "synthetic-ok", f"last-{n}")
        server.send_signal(signal.SIGINT)
        try:
            code = server.wait(90)
        except subprocess.TimeoutExpired:
            self.check("the server stopped", False, "still running after 90 s")
            return
        self.check("the server stopped", code == 0, f"exit {code}")
        self.check("receipts of the last requests survive a normal stop",
                   len(self.with_id("last-")) == 10, len(self.with_id("last-")))


def main() -> int:
    parser = argparse.ArgumentParser(description="Ray Serve demo and latency comparison")
    parser.add_argument("--out", type=Path, required=True, help="a new folder for the results")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--repeats", type=int, default=6, help="of each mode")
    parser.add_argument("--requests", type=int, default=500, help="measured in each repeat")
    args = parser.parse_args()
    if args.repeats < 1 or not 1 <= args.requests <= 10_000:
        parser.error("--repeats must be at least 1 and --requests 1..10000")
    try:
        ray_version = metadata.version("ray")
        from ray import serve  # type: ignore[import-not-found,unused-ignore]  # noqa: F401
    except (metadata.PackageNotFoundError, ImportError):
        print('Ray Serve is not installed: pip install "ray[serve]==2.61.0"')
        return 77
    import registry

    import novafabric
    out: Path = args.out.resolve()
    if out.exists():
        parser.error(f"{out} exists")
    machine = {
        "novafabric": metadata.version("novafabric"), "novafabric_from": novafabric.__file__,
        "ray": ray_version, "python": platform.python_version(), "platform": platform.platform(),
        "cpus": os.cpu_count(),
    }
    print(json.dumps(machine, indent=2), flush=True)
    demo = Demo(out, args.port)
    registry.write_registry(out / "registry.yaml", args.port)
    samples: dict[str, list[dict[str, float]]] = {}
    with (out / "server.log").open("wb") as log:
        server = subprocess.Popen(
            [sys.executable, str(HERE / "server.py"), "--port", str(args.port), "--replicas", "2",
             "--receipts", str(demo.receipts)],
            env=demo.env, cwd=out, stdout=log, stderr=log,
        )
        try:
            up = wait_for(
                lambda: server.poll() is not None or (
                    demo.ask("/v1", "synthetic-ok") == 200
                    and demo.ask("/receipts/v1", "synthetic-ok", START_ID) == 200
                ), START_SECONDS,
            )
            demo.check("the endpoint is up", up and server.poll() is None)
            if demo.check.passed:
                demo.check("the request that found it up has a receipt",
                           wait_for(demo.started, 60))
                demo.client_scenarios()
                demo.routing()
                demo.crash_and_retry()
                samples = demo.latency(args.repeats, args.requests)
                demo.stop(server)
                demo.no_payload()
        finally:
            if server.poll() is None:
                server.kill()
                server.wait()
    if not demo.check.passed:
        text = (out / "server.log").read_text(encoding="utf-8", errors="replace")
        ours = [line[:300] for line in text.splitlines() if "novafabric:" in line]
        print("---- NovaFabric in server.log ----", *ours[-40:], sep="\n")
        print("---- the end of server.log ----", text[-4000:], sep="\n")
    if samples:
        print(f"\nA loopback request to a synthetic endpoint, {args.requests} per repeat, one at a "
              "time; median (lowest to highest repeat):\n")
        print(compare(samples))
        rates = {mode: statistics.median(r["requests_per_s"] for r in repeats)
                 for mode, repeats in samples.items()}
        print("\nRequests per second, one at a time (median): "
              + ", ".join(f"{mode} {rate:.1f}" for mode, rate in rates.items()))
    costs = receipt_costs(demo.receipts) if demo.receipts.is_dir() else {}
    if costs:
        print("Receipts on disk: " + ", ".join(f"{key} {value}" for key, value in costs.items()))
    (out / "result.json").write_text(json.dumps(
        {"machine": machine, "requests": args.requests, "checks": demo.check.results,
         "latency": samples, "receipts": costs}, indent=2) + "\n", encoding="utf-8")
    print(f"\n{'all checks passed' if demo.check.passed else 'A CHECK FAILED'}; "
          f"results in {out / 'result.json'}")
    return 0 if demo.check.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
