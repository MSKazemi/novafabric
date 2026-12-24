"""``nova server`` remembers where it saw holds for as long as the app lives.

Storage mounted without a link leaves nothing behind when it goes, so only what the
server saw earlier tells "gone" from "never there". Both delete routes share that
memory across requests; two apps in one process do not.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.storage._local_worm import LocalWormAdapter  # noqa: E402

AUTH = {"Authorization": "Bearer t"}
BULK = "/v0/capsules/bulk-delete"


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("home", "cwd", "srv"):
        (tmp_path / name).mkdir()
    monkeypatch.chdir(tmp_path / "cwd")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "srv" / "capsules"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    return tmp_path


def _capsule(base: Path, run_id: str) -> Path:
    created = (datetime.now(tz=timezone.utc) - timedelta(days=400)).isoformat()
    capsule = base / "srv" / "capsules" / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(json.dumps({"run_id": run_id, "created_at": created}))
    return capsule


def _hold(root: Path) -> None:
    (root / "reg").mkdir(parents=True)
    record = {"hold_id": "hold-1", "registry": "reg", "released_at": None}
    (root / "reg" / "holds.jsonl").write_text(json.dumps(record) + "\n")


def _worm(root: Path) -> None:
    (root / "reg").mkdir(parents=True)
    LocalWormAdapter(root / "reg" / "worm.db").put("r1", b"x", 9)


def _policy(root: Path) -> None:
    (root / "reg").mkdir(parents=True)
    (root / "reg" / "retention-policy.yaml").write_text(
        "registry: reg\nretention_days: 1\ndeletion_mode: prohibited\n"
    )


def _server(base: Path) -> TestClient:
    config = ServerConfig(db_path=str(base / "home" / "registry.db"))
    config.local_token = "t"
    return TestClient(create_app(config), base_url="http://127.0.0.1", headers=AUTH)


def _bulk(client: TestClient, *run_ids: str) -> list[tuple[str, str | None]]:
    response = client.post(BULK, json={"run_ids": list(run_ids)})
    assert response.status_code == 200, response.text
    return [(r["outcome"], r.get("code")) for r in response.json()["results"]]


# ``srv/registries`` is beside the capsule store, ``home/registries`` the canonical place.
@pytest.mark.parametrize("root", ["home/registries", "srv/registries"])
@pytest.mark.parametrize(
    ("protect", "code"),
    [(_hold, "legal_hold_active"), (_worm, "worm_hold"), (_policy, "deletion_prohibited")],
    ids=["hold", "worm", "policy"],
)
def test_single_delete_still_refuses_after_the_storage_disappears(
    base: Path, protect: Callable[[Path], None], code: str, root: str
) -> None:
    capsule = _capsule(base, "r1")
    client = _server(base)
    protect(base / root)  # after the start: the first request is what sees it
    first = client.delete("/v0/capsules/r1")
    assert (first.status_code, first.json()["error"]["code"]) == (409, code), first.text

    (base / root).rename(base / "away")
    second = client.delete("/v0/capsules/r1")

    assert second.status_code == 409, second.text
    assert second.json()["error"]["code"] == "legal_hold_active"
    assert str(base) not in second.text
    assert capsule.is_dir()


@pytest.mark.parametrize("root", ["home/registries", "srv/registries"])
def test_bulk_delete_still_refuses_when_the_storage_disappears_between_batches(
    base: Path, root: str
) -> None:
    capsules = [_capsule(base, name) for name in ("r1", "r2")]
    client = _server(base)
    _hold(base / root)
    assert _bulk(client, "r1") == [("held", "legal_hold_active")]

    (base / root).rename(base / "away")

    assert _bulk(client, "r1", "r2") == [("held", "legal_hold_active")] * 2
    assert all(c.is_dir() for c in capsules)


def test_the_two_delete_routes_share_what_they_saw(base: Path) -> None:
    capsule = _capsule(base, "r1")
    client = _server(base)
    _hold(base / "home" / "registries")
    assert _bulk(client, "r1") == [("held", "legal_hold_active")]

    (base / "home" / "registries").rename(base / "away")

    assert client.delete("/v0/capsules/r1").status_code == 409
    assert capsule.is_dir()


def test_storage_lost_between_the_start_and_the_first_delete_refuses(base: Path) -> None:
    capsule = _capsule(base, "r1")
    _hold(base / "home" / "registries")
    client = _server(base)
    (base / "home" / "registries").rename(base / "away")

    assert client.delete("/v0/capsules/r1").status_code == 409
    assert _bulk(client, "r1") == [("held", "legal_hold_active")]
    assert capsule.is_dir()


def test_a_delete_works_again_once_the_storage_is_back_and_the_hold_released(base: Path) -> None:
    capsule = _capsule(base, "r1")
    registries = base / "home" / "registries"
    _hold(registries)
    client = _server(base)
    registries.rename(base / "away")
    assert client.delete("/v0/capsules/r1").status_code == 409

    (base / "away").rename(registries)
    ledger = registries / "reg" / "holds.jsonl"
    ledger.write_text(ledger.read_text().replace("null", '"2026-01-01T00:00:00+00:00"'))
    response = client.delete("/v0/capsules/r1")

    assert response.status_code == 200, response.text
    assert not capsule.exists()


def test_a_server_that_never_had_hold_storage_still_deletes(base: Path) -> None:
    capsules = [_capsule(base, name) for name in ("r1", "r2", "r3")]
    client = _server(base)

    response = client.delete("/v0/capsules/r1")

    assert response.status_code == 200, response.text
    assert _bulk(client, "r2", "r3") == [("deleted", None)] * 2
    assert not any(c.exists() for c in capsules)


def test_two_apps_in_one_process_do_not_share_what_they_saw(base: Path) -> None:
    capsules = [_capsule(base, name) for name in ("r1", "r2")]
    saw_it = _server(base)
    _hold(base / "home" / "registries")
    assert saw_it.delete("/v0/capsules/r1").status_code == 409
    (base / "home" / "registries").rename(base / "away")

    never_saw_it = _server(base)

    assert never_saw_it.delete("/v0/capsules/r2").status_code == 200
    assert saw_it.delete("/v0/capsules/r1").status_code == 409
    assert [c.is_dir() for c in capsules] == [True, False]


def test_concurrent_deletes_after_the_loss_are_all_refused(base: Path) -> None:
    names = [f"r{i}" for i in range(8)]
    capsules = [_capsule(base, name) for name in names]
    client = _server(base)
    _hold(base / "home" / "registries")
    assert client.delete("/v0/capsules/r0").status_code == 409
    (base / "home" / "registries").rename(base / "away")

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(lambda n: client.delete(f"/v0/capsules/{n}").status_code, names))

    assert codes == [409] * 8
    assert all(c.is_dir() for c in capsules)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a directory it cannot search"
)
def test_a_capsule_store_that_cannot_be_examined_does_not_stop_the_start(base: Path) -> None:
    _capsule(base, "r1")
    (base / "srv").chmod(0)
    try:
        response = _server(base).get("/health")
    finally:
        (base / "srv").chmod(0o755)

    assert response.status_code == 200
