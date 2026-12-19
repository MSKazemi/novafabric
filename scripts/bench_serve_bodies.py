"""Measure the memory ``nova serve`` uses for request bodies held at once.

Starts ``nova serve``'s app in its own process on a loopback port, opens ``--clients``
connections that each send a ``--body-mib`` MiB JSON body to ``POST /api/query``
and stop one piece short of the end, so that every body is held by the server
at the same time. Then it reads the server's peak resident memory, lets the
senders finish and counts the answers. Prints one JSON object.

    python scripts/bench_serve_bodies.py --clients 16 --body-mib 16
    python scripts/bench_serve_bodies.py --clients 16 --body-mib 16 --budget 0
    python scripts/bench_serve_bodies.py --clients 16 --body-mib 16 --content nested

``--content`` chooses what the body holds: ``padding`` (plain text: JSON padded with
spaces) or ``nested`` (the worst case this script knows for memory: one field of a hundred
levels of arrays around a long run of empty arrays; an empty array is about 64 bytes
in CPython against 3 bytes of JSON, an estimate from object sizes, not a measurement;
still valid JSON within the per-request cap).

``--budget`` is ``NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES`` for the server (``0`` is off;
the default is 64 MiB, what a shared server holds). With ``padding`` the bodies are plain
text; parsed JSON of other content takes more memory per byte received (``nested``).
Nothing here reads or writes a NovaFabric home: the server's directories are
temporary and removed at the end.
One run is one measurement, not a guarantee.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

_TOKEN = "bench-token-0123456789abcdef"
_PIECE = 1024 * 1024
_SERVER = """
import sys, uvicorn
from pathlib import Path
from novafabric.serve.app import create_app
root = Path(sys.argv[1])
(root / "runs").mkdir(parents=True)
app = create_app(token=sys.argv[3], capsule_dir=root / "runs", db_path=root / "r.db",
                 static_dir=None, loopback_bind=True)
uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning")
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _status_kib(pid: int, field: str) -> int:
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith(field + ":"):
            return int(line.split()[1])
    raise RuntimeError(f"no {field} in /proc/{pid}/status")


def _mb(kib: int) -> float:
    return round(kib / 1024, 1)


CONTENTS = ("padding", "nested")
#: Levels of arrays around the empty arrays of the ``nested`` body. Far below what
#: the JSON parser accepts, so the body is parsed, not refused for its depth.
NESTING_DEPTH = 100


def _body(size: int, content: str = "padding") -> bytes:
    """A JSON body of exactly *size* bytes that ``POST /api/query`` accepts.

    ``padding`` is the query padded with spaces. ``nested`` adds a field ``pad``:
    :data:`NESTING_DEPTH` levels of arrays around a run of empty arrays (3 bytes
    each, about 64 bytes once parsed), then spaces to the size.
    """
    query = json.dumps({"q": json.dumps({"select": ["count()"]})})
    if content == "padding":
        head = query.encode()
        if len(head) > size:
            raise ValueError("the body size is smaller than the query")
        return head + b" " * (size - len(head))
    if content != "nested":
        raise ValueError(f"unknown content {content!r}; use one of {CONTENTS}")
    head = (query[:-1] + ', "pad": ' + "[" * NESTING_DEPTH).encode()
    tail = ("]" * NESTING_DEPTH + "}").encode()
    count = (size - len(head) - len(tail) + 1) // 3  # "[]," per empty array, no last comma
    if count < 1:
        raise ValueError("the body size is too small for the nested content")
    body = head + b",".join([b"[]"] * count) + tail
    return body + b" " * (size - len(body))


async def _client(
    port: int, body: bytes, hold: asyncio.Event, release: asyncio.Event
) -> int:
    """Send *body* but its last piece until *release*; return the answer's status."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    head = (
        "POST /api/query HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        f"Authorization: Bearer {_TOKEN}\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    )
    writer.write(head.encode())
    answer: asyncio.Future[bytes] = asyncio.ensure_future(reader.read(64))
    cut = len(body) - _PIECE
    try:
        for start in range(0, cut, _PIECE):
            writer.write(body[start : min(start + _PIECE, cut)])
            await writer.drain()
            if answer.done():
                break
        hold.set()
        if not answer.done():
            await release.wait()
            writer.write(body[cut:])
            await writer.drain()
    except (ConnectionError, OSError):
        pass  # the server answered and closed
    finally:
        hold.set()  # a refused body is "held" too: nothing more will be sent
    first = await asyncio.wait_for(answer, 60)
    writer.close()
    return int(first.split(b" ", 2)[1]) if first.startswith(b"HTTP/") else 0


async def _run(
    port: int, pid: int, clients: int, size: int, content: str
) -> dict[str, Any]:
    body = _body(size, content)
    release = asyncio.Event()
    holds = [asyncio.Event() for _ in range(clients)]
    tasks = [asyncio.ensure_future(_client(port, body, h, release)) for h in holds]
    await asyncio.wait_for(asyncio.gather(*(h.wait() for h in holds)), 120)
    await asyncio.sleep(1.0)
    held = {"peak_rss_mb": _mb(_status_kib(pid, "VmHWM")), "rss_mb": _mb(_status_kib(pid, "VmRSS"))}
    release.set()
    statuses = await asyncio.gather(*tasks)
    return {
        **held,
        "served": sum(1 for s in statuses if s == 200),
        "refused_503": sum(1 for s in statuses if s == 503),
        "other": sum(1 for s in statuses if s not in (200, 503)),
    }


#: What a shared server holds by default.
DEFAULT_BUDGET = 64 * 1024 * 1024


def measure(
    clients: int, body_bytes: int, budget: int = DEFAULT_BUDGET, content: str = "padding"
) -> dict[str, Any]:
    """The server's memory with *clients* bodies of *body_bytes* held at once.

    The server binds loopback only, where the budget is off unless it is set, so
    *budget* is always set: ``0`` measures without it."""
    if body_bytes <= _PIECE:
        raise ValueError("a body must be larger than one piece (1 MiB)")
    _body(body_bytes, content)  # refuse an unknown content before a server starts
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NOVA_", "NOVAFABRIC_"))}
    env["NOVA_SERVE_MAX_BODY_BYTES"] = str(max(body_bytes, 16 * 1024 * 1024))
    env["NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES"] = str(budget)
    port = _free_port()
    with tempfile.TemporaryDirectory(prefix="nova-body-bench-") as tmp:
        env["HOME"] = tmp
        server = subprocess.Popen(
            [sys.executable, "-c", _SERVER, str(Path(tmp) / "srv"), str(port), _TOKEN],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if server.poll() is not None:
                    raise RuntimeError(f"the server exited with {server.returncode}")
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("the server did not start")
            idle = _mb(_status_kib(server.pid, "VmRSS"))
            result = asyncio.run(_run(port, server.pid, clients, body_bytes, content))
        finally:
            server.terminate()
            server.wait(30)
    return {
        "clients": clients,
        "body_bytes": body_bytes,
        "budget_bytes": budget,
        "content": content,
        "idle_rss_mb": idle,
        **result,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure nova serve's request-body memory.")
    parser.add_argument("--clients", type=int, default=8, help="bodies sent at once")
    parser.add_argument("--body-mib", type=int, default=16, help="size of each body, in MiB")
    parser.add_argument(
        "--budget", type=int, default=DEFAULT_BUDGET,
        help="NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES for the server; 0 is off "
        "(default: 64 MiB, what a shared server holds)",
    )
    parser.add_argument(
        "--content", choices=CONTENTS, default="padding",
        help="what each body holds: padding (JSON padded with spaces, plain text) or "
        "nested (100 levels of arrays around a long run of empty arrays: the worst "
        "case for parse memory, valid JSON within the per-request cap)",
    )
    args = parser.parse_args(argv)
    if args.budget < 0:
        parser.error("--budget must not be negative")
    if args.clients < 1 or args.body_mib < 2:
        parser.error("--clients must be at least 1 and --body-mib at least 2")
    print(json.dumps(
        measure(args.clients, args.body_mib * 1024 * 1024, args.budget, args.content)
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
