"""``POST /v0/evidence`` builds in a worker thread, one per run and two at once.

Every request builds. Built on the event loop, repeated exports stalled the server.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.evidence.bundle import EvidenceBundleBuilder  # noqa: E402

from .test_evidence_failed_exports_leave_no_entry import (  # noqa: E402
    CLEAN_RUN,
    _fresh_bundle_registry,  # noqa: F401
    _write_capsule,
    client,  # noqa: F401
)


def _async_client(client: TestClient) -> httpx.AsyncClient:  # noqa: F811
    transport = httpx.ASGITransport(app=client.app)
    return httpx.AsyncClient(transport=transport, base_url="http://testserver")


def test_the_server_answers_while_a_bundle_is_built(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    build = EvidenceBundleBuilder.build
    release = threading.Event()
    released: list[bool] = []

    def held(self: EvidenceBundleBuilder) -> Path:
        released.append(release.wait(timeout=20))
        return build(self)

    monkeypatch.setattr(EvidenceBundleBuilder, "build", held)

    async def scenario() -> tuple[int, int]:
        async with _async_client(client) as http:
            export = asyncio.create_task(http.post("/v0/evidence", json={"run_id": CLEAN_RUN}))
            other = await http.get("/v0/evidence/no-such-bundle")
            release.set()
            return other.status_code, (await export).status_code

    assert asyncio.run(scenario()) == (404, 202)
    assert released == [True]


@pytest.mark.parametrize(("runs", "most"), [(1, 1), (4, 2)], ids=["one-run", "four-runs"])
def test_builds_are_bounded(
    client: TestClient,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runs: int,
    most: int,
) -> None:
    ids = [CLEAN_RUN] + [f"01EVFL000000000000000001{n:02d}" for n in range(1, runs)]
    for run_id in ids[1:]:
        _write_capsule(tmp_path / "runs", run_id, unsafe_skips=[])
    build = EvidenceBundleBuilder.build
    guard = threading.Lock()
    active: list[int] = [0]
    seen: list[int] = []

    def counted(self: EvidenceBundleBuilder) -> Path:
        with guard:
            active[0] += 1
            seen.append(active[0])
        try:
            time.sleep(0.2)
            return build(self)
        finally:
            with guard:
                active[0] -= 1

    monkeypatch.setattr(EvidenceBundleBuilder, "build", counted)

    async def scenario() -> list[Any]:
        async with _async_client(client) as http:
            posts = [http.post("/v0/evidence", json={"run_id": ids[n % runs]}) for n in range(4)]
            return await asyncio.gather(*posts)

    assert [r.status_code for r in asyncio.run(scenario())] == [202] * 4
    assert len(seen) == 4
    assert max(seen) == most
