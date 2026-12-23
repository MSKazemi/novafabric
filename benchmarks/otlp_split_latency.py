"""Latency of OTLP trace ingest with one capsule per trace (ADR-0344).

Starts a real ``nova serve`` on the loopback interface with a fresh
``NOVAFABRIC_HOME``, seals with ``nova seal init``, and times
``POST /api/otlp/v1/traces`` for requests of 1, 8 and 32 traces, with
``NOVA_OTLP_SPLIT_TRACES`` on and off. With a timestamp authority (TSA) the
authority is a local one built on ``openssl ts``, so the numbers hold no network
round trip to a real TSA. Nothing leaves the machine.

    python benchmarks/otlp_split_latency.py            # 30 samples per case
    python benchmarks/otlp_split_latency.py --n 100

Needs the ``novafabric[serve]`` install of this checkout and ``openssl``.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import platform
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

TRACE_COUNTS = (1, 8, 32)
_ids = itertools.count(1)


def _span(trace_id: str, attrs: dict[str, str]) -> dict[str, Any]:
    return {
        "name": attrs["gen_ai.operation.name"],
        "traceId": trace_id,
        "spanId": f"{next(_ids):016x}",
        "startTimeUnixNano": "1700000000000000000",
        "endTimeUnixNano": "1700000001000000000",
        "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attrs.items()],
    }


def payload(traces: int) -> bytes:
    """*traces* traces of four spans each: one agent, two model calls, one tool call."""
    message = json.dumps([{"role": "user", "parts": [{"type": "text", "content": "x" * 512}]}])
    chat = {
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "gpt-4o",
        "gen_ai.input.messages": message,
    }
    spans = []
    for _ in range(traces):
        trace_id = f"{next(_ids):032x}"
        spans += [
            _span(trace_id, {"gen_ai.operation.name": "invoke_agent"}),
            _span(trace_id, chat),
            _span(trace_id, chat),
            _span(trace_id, {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "t"}),
        ]
    return json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}).encode()


def _openssl(*args: str) -> None:
    subprocess.run(["openssl", *args], check=True, capture_output=True)


def start_tsa(work: Path) -> tuple[ThreadingHTTPServer, list[int]]:
    """A local RFC 3161 authority; returns the server and a request counter."""
    work.mkdir()
    _openssl(
        "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=Local benchmark TSA",
        "-addext", "extendedKeyUsage=critical,timeStamping",
        "-keyout", str(work / "tsa.key"), "-out", str(work / "tsa.crt"),
    )
    (work / "serial").write_text("01\n")
    (work / "tsa.cnf").write_text(
        "[tsa]\ndefault_tsa = local\n[local]\n"
        f"serial = {work / 'serial'}\nsigner_cert = {work / 'tsa.crt'}\n"
        f"signer_key = {work / 'tsa.key'}\nsigner_digest = sha256\n"
        "default_policy = 1.2.3.4.1\ndigests = sha256\n"
    )
    served: list[int] = []
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — http.server's name
            query = self.rfile.read(int(self.headers["Content-Length"]))
            with lock:  # openssl rewrites the serial file
                (work / "q.tsq").write_bytes(query)
                _openssl(
                    "ts", "-reply", "-config", str(work / "tsa.cnf"),
                    "-queryfile", str(work / "q.tsq"), "-out", str(work / "r.tsr"),
                )
                reply = (work / "r.tsr").read_bytes()
                served.append(1)
            self.send_response(200)
            self.send_header("Content-Type", "application/timestamp-reply")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, served


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _environment(home: Path, split: bool) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("NOVAFABRIC_", "NOVA_")) and "proxy" not in k.lower()
    }
    env["NOVAFABRIC_HOME"] = str(home)
    if split:
        env["NOVA_OTLP_SPLIT_TRACES"] = "1"
    return env


def _post(port: int, token: str, body: bytes) -> tuple[float, dict[str, Any]]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/otlp/v1/traces",
        data=body,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    started = time.perf_counter()
    with urllib.request.urlopen(request, timeout=600) as response:  # noqa: S310 — loopback
        answer = json.load(response)
    return time.perf_counter() - started, answer


def p95(samples: list[float]) -> float:
    """95th percentile with linear interpolation; with few samples it sits near the maximum."""
    return statistics.quantiles(samples, n=20, method="inclusive")[-1]


def hardware(work: Path) -> str:
    """CPU model, memory and the filesystem the capsules are written to (Linux only)."""
    cpu = next(
        line.split(":", 1)[1].strip()
        for line in Path("/proc/cpuinfo").read_text().splitlines()
        if line.startswith("model name")
    )
    ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**30
    disk = subprocess.run(["df", "-T", str(work)], check=True, capture_output=True, text=True)
    return f"{cpu} · {ram:.0f} GiB · {disk.stdout.splitlines()[-1].split()[1]} · Python " + (
        platform.python_version()
    )


def run_case(work: Path, *, split: bool, tsa: bool, n: int) -> list[dict[str, Any]]:
    """One server with a fresh home; *n* timed requests per trace count."""
    home = work / f"home-split{int(split)}-tsa{int(tsa)}"
    home.mkdir()
    capsules = home / "capsules"
    capsules.mkdir()
    env = _environment(home, split)
    nova = [sys.executable, "-m", "novafabric.cli.main"]
    subprocess.run([*nova, "seal", "init"], env=env, check=True, capture_output=True)
    authority = None
    served: list[int] = []
    if tsa:
        authority, served = start_tsa(work / f"tsa-split{int(split)}")
        config = home / "novaseal.yaml"
        lines = [x for x in config.read_text().splitlines() if not x.startswith("tsa_url")]
        lines.append(f"tsa_url: http://127.0.0.1:{authority.server_address[1]}/")
        config.write_text("\n".join(lines) + "\n")

    port = _free_port()
    log = (home / "serve.log").open("wb")
    server = subprocess.Popen(
        [*nova, "serve", "--experimental", "--no-browser", "--port", str(port),
         "--capsule-dir", str(capsules)],
        env=env, stdout=log, stderr=log,
    )
    rows = []
    try:
        token_file = home / ".serve-token"
        deadline = time.monotonic() + 180
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                if token_file.is_file():
                    break
            except OSError:
                pass
            if server.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"nova serve did not start: {home / 'serve.log'}")
            time.sleep(0.2)
        token = token_file.read_text().strip()
        _post(port, token, payload(1))  # warm-up: first-use imports, not timed

        for traces in TRACE_COUNTS:
            expected = traces if split else 1
            samples = []
            for _ in range(n):
                before = len(served)
                elapsed, answer = _post(port, token, payload(traces))
                # A number for a request that did not seal would measure nothing.
                assert len(answer["capsules"]) == expected, answer
                assert answer["sealed"] is True, answer
                assert not tsa or len(served) - before == expected, len(served) - before
                samples.append(elapsed)
            rows.append({
                "split": split, "tsa": tsa, "traces": traces, "capsules": expected,
                "n": n, "median_s": statistics.median(samples), "p95_s": p95(samples),
                "samples_s": [round(x, 4) for x in samples],
                "min_s": min(samples), "max_s": max(samples),
            })
            print(json.dumps(rows[-1]), flush=True)
    finally:
        server.terminate()
        server.wait(timeout=30)
        log.close()
        if authority is not None:
            authority.shutdown()
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="OTLP split-trace ingest latency")
    parser.add_argument("--n", type=int, default=30, help="timed requests per case (at least 2)")
    args = parser.parse_args()
    print(f"{platform.platform()} · {os.cpu_count()} CPUs · load {os.getloadavg()}")
    rows = []
    with tempfile.TemporaryDirectory(prefix="nova-otlp-bench-") as tmp:
        print(hardware(Path(tmp)))
        for tsa, split in itertools.product((False, True), (True, False)):
            rows += run_case(Path(tmp), split=split, tsa=tsa, n=args.n)
    print(f"load at end {os.getloadavg()}\n")
    print("| seal | split | traces | capsules | median s | p95 s | min s | max s |")
    print("|---|---|---|---|---|---|---|---|")
    for row in rows:
        print(
            f"| {'local + TSA' if row['tsa'] else 'local'} | {'on' if row['split'] else 'off'} "
            f"| {row['traces']} | {row['capsules']} | {row['median_s']:.3f} "
            f"| {row['p95_s']:.3f} | {row['min_s']:.3f} | {row['max_s']:.3f} |"
        )


if __name__ == "__main__":
    main()
