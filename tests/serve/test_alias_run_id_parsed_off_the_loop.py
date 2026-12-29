"""A run asked for by its manifest ``run_id`` is parsed off the event loop too.

The directory of an imported capsule need not be named after its run. Such a request
reads every manifest of the store before it finds the run.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from _manifest_loop_watch import (  # noqa: E402
    RUN_ID,
    manifest_text,
    record_parses,
    run_get_routes,
    url_of,
)
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.capsule_access import manifest_run_ids  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[TestClient, list[str]]]:
    runs = tmp_path / "runs"
    cdir = runs / "imported-run"
    cdir.mkdir(parents=True)
    (cdir / "capsule.yaml").write_text(manifest_text(RUN_ID))
    app = create_app(
        token=TOKEN,
        capsule_dir=runs,
        db_path=tmp_path / "r.db",
        static_dir=None,
        loopback_bind=True,
    )
    routes = run_get_routes(app)
    with TestClient(app) as client:
        yield client, routes


def test_no_get_route_of_one_run_parses_on_the_loop_for_a_manifest_run_id(
    served: tuple[TestClient, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, routes = served
    parses = record_parses(monkeypatch)
    on_the_loop: dict[str, int] = {}
    reached = 0

    for route in routes:
        before = len(parses)
        # The index of manifest run ids is built again for each route.
        manifest_run_ids._by_store.clear()  # noqa: SLF001
        answer = client.get(url_of(route, RUN_ID), headers=HEADERS)
        reached += answer.status_code == 200
        if any(parses[before:]):
            on_the_loop[route] = answer.status_code

    assert reached > 5 and parses, "the run was not found by its manifest run_id"
    assert not on_the_loop, f"these routes parse the manifest on the event loop: {on_the_loop}"
