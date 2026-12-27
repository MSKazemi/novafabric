"""How long the largest request body holds the event loop, route by route.

A measurement, not a test of the suite: the name keeps it out of collection, as each
spec case takes minutes and some GiB of memory. Run it by naming the file::

    uv run pytest tests/bench/measure_request_body_stalls.py -s

Each case sends one body of at most 16 MiB, the default cap of both servers, and prints
the answer's status, the time the request took and the longest time the event loop did
not run a 10 ms timer meanwhile, which is what every other request waits. The spec and
query bodies are YAML flow sequences of one-character items, the most nodes a byte can
buy. One run is one measurement, not a guarantee.
"""

from __future__ import annotations

import asyncio
import json
import time
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

import httpx  # noqa: E402

from novafabric.serve.app import create_app as create_serve  # noqa: E402
from novafabric.server.app import create_app as create_server  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

CAP = 16 * 1024 * 1024
TOKEN = "body-stall-token-0123456789abcdef"
TICK = 0.01

_SPEC_HEAD = (
    'novafabric_spec_version: "1"\nasset_type: prompt\nname: large\nversion: "1.0.0"\n'
    'status: development\nspec:\n  template: "Analyze this input."\n'
    "extensions:\n  com.example.data: "
)


def _filled(payload: Callable[[int], dict[str, Any]]) -> bytes:
    """The body of *payload* with the most items that stays within the cap."""

    def encoded(items: int) -> bytes:
        return json.dumps(payload(items), ensure_ascii=False).encode()

    fixed = len(encoded(0))
    per_thousand = len(encoded(1000)) - fixed
    return encoded((CAP - fixed) * 1000 // per_thousand)


def _nodes(items: int) -> str:
    return "[" + "0," * items + "0]"


def _spec_body(**extra: Any) -> bytes:
    return _filled(lambda n: {"spec_yaml": _SPEC_HEAD + _nodes(n) + "\n", **extra})


def _query_body() -> bytes:
    return _filled(lambda n: {"q": "x: " + _nodes(n)})


def _role_body() -> bytes:
    return _filled(lambda n: {"subject": "\u200d" * n, "role": "reader"})


#: name -> (server, path, body, expected status)
CASES: dict[str, tuple[str, str, Callable[[], bytes], int]] = {
    "serve validate-spec": ("serve", "/api/validate-spec", _spec_body, 200),
    "serve register": ("serve", "/api/assets", lambda: _spec_body(confirmed=True), 200),
    "serve register-from-yaml": (
        "serve", "/api/assets/register-from-yaml", _spec_body, 200,
    ),
    "server register": ("server", "/v0/assets", _spec_body, 201),
    "serve query": ("serve", "/api/query", _query_body, 422),
    "serve role name": ("serve", "/api/admin/roles", _role_body, 422),
    "server role name": ("server", "/v0/admin/roles", _role_body, 422),
}


def _app(server: str, root: Path) -> tuple[Any, str, dict[str, str]]:
    if server == "server":
        config = ServerConfig(db_path=str(root / "server.db"), insecure_no_auth=True)
        return create_server(config), "http://127.0.0.1:8000", {}
    (root / "runs").mkdir()
    app = create_serve(
        capsule_dir=root / "runs", token=TOKEN, db_path=root / "registry.db", static_dir=None
    )
    return app, "http://127.0.0.1:4321", {"Authorization": f"Bearer {TOKEN}"}


async def _measured(
    app: Any, base_url: str, headers: dict[str, str], path: str, body: bytes
) -> tuple[int, float, float]:
    """``(status, seconds, longest loop stall in seconds)`` of one request."""
    longest = [0.0]

    async def tick() -> None:
        last = time.perf_counter()
        while True:
            await asyncio.sleep(TICK)
            now = time.perf_counter()
            longest[0] = max(longest[0], now - last - TICK)
            last = now

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=base_url, timeout=None
        ) as client:
            ticker = asyncio.create_task(tick())
            await asyncio.sleep(0.1)
            longest[0] = 0.0
            start = time.perf_counter()
            answer = await client.post(
                path, content=body, headers={**headers, "Content-Type": "application/json"}
            )
            seconds = time.perf_counter() - start
            await asyncio.sleep(2 * TICK)  # the tick that a stall at the very end delayed
            ticker.cancel()
    return answer.status_code, seconds, longest[0]


@pytest.mark.parametrize("case", list(CASES))
def test_stall(case: str, tmp_path: Path) -> None:
    server, path, build, expected = CASES[case]
    body = build()
    assert CAP * 0.99 < len(body) <= CAP

    app, base_url, headers = _app(server, tmp_path)
    status, seconds, stall = asyncio.run(_measured(app, base_url, headers, path, body))

    _report(case, path, body, status, seconds, stall)
    assert status == expected


def test_stall_of_many_dependencies(tmp_path: Path) -> None:
    """The registry transaction runs on the loop, and writes one edge per dependency."""
    names = ",".join(f"dep-{i}@1" for i in range(100_000))
    body = json.dumps(
        {"spec_yaml": _SPEC_HEAD + "[0]\ndependencies: [" + names + "]\n"}
    ).encode()

    app, base_url, headers = _app("server", tmp_path)
    status, seconds, stall = asyncio.run(_measured(app, base_url, headers, "/v0/assets", body))

    _report("server register, 100,000 dependencies", "/v0/assets", body, status, seconds, stall)
    assert status == 201


def _report(
    case: str, path: str, body: bytes, status: int, seconds: float, stall: float
) -> None:
    line = (
        f"STALL {case}: POST {path} {len(body):,} bytes -> {status} in {seconds:.1f} s, "
        f"longest loop stall {stall:.2f} s"
    )
    print(f"\n{line}")
    warnings.warn(line, stacklevel=2)  # the warnings summary shows it under xdist too
