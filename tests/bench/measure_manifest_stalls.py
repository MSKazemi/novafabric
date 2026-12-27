"""How long a capsule manifest at the read limit holds the event loop, route by route.

A measurement, not a test of the suite: the name keeps it out of collection, as each
case takes minutes and some GiB of memory. Run it by naming the file::

    uv run pytest tests/bench/measure_manifest_stalls.py -s

Each case reads one run whose ``capsule.yaml`` is the largest a server reads, 16 MiB, and
prints the answer's status, the time the request took and the longest time the event
loop did not run a 10 ms timer meanwhile, which is what every other request waits. The
manifest is a YAML flow sequence of one-character items, the most nodes a byte can buy,
in a field that only the run detail of ``nova serve`` repeats. ``nova serve`` is a local
one, with no read limits of its own. One run is one measurement, not a guarantee.
"""

from __future__ import annotations

import asyncio
import json
import time
import warnings
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

import httpx  # noqa: E402

from novafabric._capsule_fs import MAX_CAPSULE_MANIFEST_BYTES  # noqa: E402
from novafabric.serve.app import create_app as create_serve  # noqa: E402
from novafabric.server.app import create_app as create_server  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

TOKEN = "body-stall-token-0123456789abcdef"
TICK = 0.01
RUN_ID = "01KE0000000000000000000001"
CHILD_ID = "01KE0000000000000000000002"

_HEAD = (
    f"run_id: {RUN_ID}\nstatus: success\nexit_code: 0\n"
    "created_at: '2026-01-01T00:00:00+00:00'\ncommand: [python, -V]\n"
    "extensions:\n  com.example.data: "
)

#: name -> (server, path)
CASES = {
    "server get capsule": ("server", f"/v0/capsules/{RUN_ID}"),
    "serve run detail": ("serve", f"/api/runs/{RUN_ID}"),
    "serve forensics-timeline": ("serve", f"/api/runs/{RUN_ID}/forensics-timeline"),
    "serve children": ("serve", f"/api/runs/{RUN_ID}/children"),
}


def _store(root: Path) -> Path:
    runs = root / "runs"
    (runs / RUN_ID).mkdir(parents=True)
    items = (MAX_CAPSULE_MANIFEST_BYTES - len(_HEAD) - len("[0]\n")) // 2
    text = _HEAD + "[" + "0," * items + "0]\n"
    assert MAX_CAPSULE_MANIFEST_BYTES - 2 <= len(text) <= MAX_CAPSULE_MANIFEST_BYTES
    (runs / RUN_ID / "capsule.yaml").write_text(text)
    (runs / CHILD_ID).mkdir()
    (runs / CHILD_ID / "capsule.yaml").write_text(f"run_id: {CHILD_ID}\nstatus: success\n")
    edge = {"parent_run_id": RUN_ID, "edge_type": "spawned"}
    (runs / CHILD_ID / "lineage.jsonl").write_text(json.dumps(edge) + "\n")
    return runs


def _app(
    server: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, str, dict[str, str]]:
    runs = _store(root)
    if server == "server":
        monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(runs))
        config = ServerConfig(db_path=str(root / "server.db"), insecure_no_auth=True)
        return create_server(config), "http://127.0.0.1:8000", {}
    app = create_serve(
        capsule_dir=runs,
        token=TOKEN,
        db_path=root / "registry.db",
        static_dir=None,
        loopback_bind=True,
    )
    return app, "http://127.0.0.1:4321", {"Authorization": f"Bearer {TOKEN}"}


async def _measured(
    app: Any, base_url: str, headers: dict[str, str], path: str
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
            await asyncio.sleep(0.5)
            longest[0] = 0.0
            start = time.perf_counter()
            answer = await client.get(path, headers=headers)
            seconds = time.perf_counter() - start
            await asyncio.sleep(2 * TICK)  # the tick that a stall at the very end delayed
            ticker.cancel()
    return answer.status_code, seconds, longest[0]


@pytest.mark.xdist_group("manifest-stalls")  # one at a time: each takes some GiB
@pytest.mark.parametrize("case", list(CASES))
def test_stall(case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    server, path = CASES[case]
    app, base_url, headers = _app(server, tmp_path, monkeypatch)

    status, seconds, stall = asyncio.run(_measured(app, base_url, headers, path))

    line = f"STALL {case}: {status} in {seconds:.1f} s, longest loop stall {stall:.2f} s"
    print(f"\n{line}")
    warnings.warn(line, stacklevel=1)  # the warnings summary shows it under xdist too
    assert status == 200
