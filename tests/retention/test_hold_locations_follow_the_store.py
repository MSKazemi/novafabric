"""A protection kept beside the capsule store is honoured wherever the store's link leads.

``nova serve`` works on the resolved store, but the holds, WORM locks and policies
may lie beside the store *as configured*, and the storage behind either can go away
while a server or a sweep runs. A location that was there and is gone is unreadable
state, which refuses, never "no hold".
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.cli.main import app as cli  # noqa: E402
from novafabric.evidence.cart import capsule_holds  # noqa: E402
from novafabric.pii.dek import DEKStore  # noqa: E402
from novafabric.retention import holds  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.server import capsule_delete, deps  # noqa: E402
from novafabric.server.app import create_app as create_server  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.storage._local_worm import LocalWormAdapter  # noqa: E402

RUN = "run-1"
AUTH = {"Authorization": "Bearer t"}


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "home").mkdir()
    (tmp_path / "cwd").mkdir()
    monkeypatch.chdir(tmp_path / "cwd")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    for name in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_DB_PATH", "NOVA_PII_PEPPER"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _capsule(store: Path, run_id: str = RUN, *, subject: str | None = None) -> Path:
    created = (datetime.now(tz=timezone.utc) - timedelta(days=400)).isoformat()
    metadata = {"tags": "trade"} | ({"pii_subject_id": subject} if subject else {})
    capsule = store / run_id
    capsule.mkdir(parents=True)
    manifest = {"run_id": run_id, "created_at": created, "metadata": metadata}
    (capsule / "capsule.json").write_text(json.dumps(manifest))
    (capsule / "capsule.yaml").write_text(json.dumps(manifest))
    return capsule


def _hold(root: Path, *, released: bool = False) -> None:
    (root / "reg").mkdir(parents=True, exist_ok=True)
    stamp = "2026-01-01T00:00:00+00:00" if released else None
    record = {"hold_id": "hold-1", "registry": "reg", "released_at": stamp}
    (root / "reg" / "holds.jsonl").write_text(json.dumps(record) + "\n")


def _worm(root: Path) -> None:
    (root / "reg").mkdir(parents=True)
    LocalWormAdapter(root / "reg" / "worm.db").put(RUN, b"x", 9)


def _policy(root: Path, *, days: int, mode: str, bindings: str = "", registry: str = "reg") -> None:
    (root / registry).mkdir(parents=True, exist_ok=True)
    (root / registry / "retention-policy.yaml").write_text(
        f"registry: {registry}\nretention_days: {days}\ndeletion_mode: {mode}\n{bindings}"
    )


def _linked_store(base: Path) -> tuple[Path, Path]:
    """``(store as configured, storage)``: ``srv/capsules`` links into ``mnt/x``."""
    disk = base / "mnt" / "x"
    (disk / "capsules").mkdir(parents=True)
    (base / "srv").mkdir()
    (base / "srv" / "capsules").symlink_to(disk / "capsules")
    return base / "srv" / "capsules", disk


def _serve(base: Path, store: Path) -> TestClient:
    app = create_app(
        token="t",
        capsule_dir=store.resolve(),  # as ``nova serve`` passes it
        hold_store=store,
        db_path=base / "home" / "registry.db",
    )
    return TestClient(app, base_url="http://127.0.0.1", headers=AUTH)


# -- the dashboard delete route ----------------------------------------------


@pytest.mark.parametrize(
    ("protect", "code"),
    [
        (_hold, "legal_hold_active"),
        (_worm, "worm_hold"),
        (lambda r: _policy(r, days=1, mode="prohibited"), "deletion_prohibited"),
        (lambda r: _policy(r, days=9999, mode="defensible"), "retention_window_active"),
    ],
    ids=["hold", "worm", "prohibited", "window"],
)
@pytest.mark.parametrize("beside", ["link", "target"])
def test_serve_delete_honours_what_lies_beside_either_end_of_the_link(
    base: Path, beside: str, protect: Callable[[Path], None], code: str
) -> None:
    store, disk = _linked_store(base)
    capsule = _capsule(disk / "capsules")
    protect((base / "srv" if beside == "link" else disk) / "registries")

    response = _serve(base, store).delete(f"/api/runs/{RUN}")

    assert response.status_code == 409, response.text
    assert response.json()["detail"].startswith(code)
    assert capsule.is_dir()


def test_serve_delete_still_works_without_a_protection(base: Path) -> None:
    store, disk = _linked_store(base)
    capsule = _capsule(disk / "capsules")
    _hold(base / "srv" / "registries", released=True)

    response = _serve(base, store).delete(f"/api/runs/{RUN}")

    assert response.status_code == 200, response.text
    assert not capsule.exists()


def test_a_store_link_moved_while_serving_keeps_both_places_in_force(base: Path) -> None:
    store, disk = _linked_store(base)
    capsule = _capsule(disk / "capsules")
    _hold(disk / "registries")
    client = _serve(base, store)
    (base / "new" / "capsules").mkdir(parents=True)
    store.unlink()
    store.symlink_to(base / "new" / "capsules")

    assert client.get("/api/holds").json()["total_active"] == 1
    assert client.delete(f"/api/runs/{RUN}").status_code == 409
    assert capsule.is_dir()


def test_the_evidence_cart_reports_a_hold_beside_the_store_link(base: Path) -> None:
    store, _ = _linked_store(base)
    _hold(base / "srv" / "registries")

    found = capsule_holds(store.resolve(), locations=holds.HoldLocations(store))

    assert found == ("hold-1",)


# -- storage that goes away while a server runs ------------------------------


@pytest.mark.parametrize("linked", [True, False], ids=["linked", "direct"])
def test_a_hold_whose_storage_goes_away_is_listed_as_unreadable(
    base: Path, linked: bool
) -> None:
    store, disk = _linked_store(base)
    _hold(disk / "registries")
    client = _serve(base, store if linked else disk / "capsules")
    deks = DEKStore(base / "home" / "dek.db")
    deks.get_or_create_dek("subj")
    (base / "mnt").rename(base / "mnt-away")

    listed = client.get("/api/holds").json()
    erased = client.post(
        "/api/compliance/pii/erase", json={"subject_id": "subj", "retention_months": 0}
    )

    assert listed["total_active"] >= 1, listed
    ids = [h["hold_id"] for r in listed["registries"] for h in r["holds"]]
    assert all(i.startswith(holds.CORRUPT_HOLD_PREFIX) for i in ids), ids
    assert erased.status_code == 409, erased.text
    assert deks.get_dek("subj") is not None
    deks.close()

    (base / "mnt-away").rename(base / "mnt")  # back: the hold itself is shown again
    listed = client.get("/api/holds").json()
    assert [h["hold_id"] for r in listed["registries"] for h in r["holds"]] == ["hold-1"]


@pytest.mark.parametrize("protect", [_hold, _worm], ids=["hold", "worm"])
def test_serve_delete_refuses_when_only_the_registries_go_away(
    base: Path, protect: Callable[[Path], None]
) -> None:
    store, disk = _linked_store(base)
    capsule = _capsule(disk / "capsules")
    protect(disk / "registries")
    client = _serve(base, store)
    (disk / "registries").rename(base / "away")

    response = client.delete(f"/api/runs/{RUN}", params={"force": "true"})

    assert response.status_code == 409, response.text
    assert capsule.is_dir()


# -- storage that goes away during a sweep or a batch ------------------------

_BINDING = "bindings:\n  - {{id: b, match: {{tag: trade}}, window: P90D, action: {action}}}\n"


def _apply(store: Path) -> Any:
    args = ["retention", "apply", "-r", "prod", "--capsule-dir", str(store)]
    return CliRunner().invoke(cli, [*args, "--yes", "--json", "--retention-months", "0"])


@pytest.mark.parametrize("lost", ["mnt", "mnt/x/registries"], ids=["storage", "registries"])
@pytest.mark.parametrize("linked", [True, False], ids=["linked", "direct"])
def test_storage_lost_after_the_first_shred_keeps_the_next_key(
    base: Path, monkeypatch: pytest.MonkeyPatch, linked: bool, lost: str
) -> None:
    store, disk = _linked_store(base)
    binding = _BINDING.format(action="crypto-shred")
    _policy(
        base / "home" / "registries", registry="prod", days=1, mode="defensible", bindings=binding
    )
    _hold(disk / "registries", released=True)
    deks = DEKStore(base / "home" / "dek.db")
    for subject in ("s1", "s2"):
        _capsule(disk / "capsules", f"cap-{subject}", subject=subject)
        deks.get_or_create_dek(subject)
    real = DEKStore.erase_subject

    def erase_then_lose(self: DEKStore, *args: Any, **kwargs: Any) -> Any:
        result = real(self, *args, **kwargs)
        if (base / lost).exists():
            (base / lost).rename(base / "away")
        return result

    monkeypatch.setattr(DEKStore, "erase_subject", erase_then_lose)

    result = _apply(store if linked else disk / "capsules")

    left = [deks.get_dek(subject) is not None for subject in ("s1", "s2")]
    deks.close()
    assert left == [False, True], result.output
    printed = json.loads(result.stdout)
    [second] = [r for r in printed["due"] + printed["held"] if r["item_id"] == "cap-s2"]
    assert second["outcome"] == "skipped"
    assert "legal_hold_active" in second["reason"]


def _lose_after_first_delete(monkeypatch: pytest.MonkeyPatch, registries: Path) -> None:
    real = capsule_delete.execute_delete

    def delete_then_lose(*args: Any, **kwargs: Any) -> Any:
        outcome = real(*args, **kwargs)
        if registries.exists():
            registries.rename(registries.with_name("away"))
        return outcome

    monkeypatch.setattr(capsule_delete, "execute_delete", delete_then_lose)


@pytest.mark.parametrize("protect", [_hold, _worm], ids=["hold", "worm"])
def test_registries_lost_after_the_first_purge_keep_the_next_capsule(
    base: Path, monkeypatch: pytest.MonkeyPatch, protect: Callable[..., None]
) -> None:
    store = base / "srv" / "capsules"
    capsules = [_capsule(store, name) for name in ("cap-1", "cap-2")]
    binding = _BINDING.format(action="purge")
    _policy(
        base / "home" / "registries", registry="prod", days=1, mode="defensible", bindings=binding
    )
    if protect is _hold:
        _hold(base / "srv" / "registries", released=True)
    else:
        protect(base / "srv" / "registries")  # locks a capsule that is not in the sweep
    _lose_after_first_delete(monkeypatch, base / "srv" / "registries")

    result = _apply(store)

    assert [c.is_dir() for c in capsules] == [False, True], result.output


def test_registries_lost_during_a_bulk_delete_keep_the_next_capsule(
    base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = base / "srv" / "capsules"
    capsules = [_capsule(store, name) for name in ("cap-1", "cap-2")]
    _hold(base / "srv" / "registries", released=True)
    _lose_after_first_delete(monkeypatch, base / "srv" / "registries")
    config = ServerConfig(db_path=str(base / "home" / "registry.db"))
    config.local_token = "t"
    app = create_server(config)
    app.dependency_overrides[deps.get_capsule_dir] = lambda: store
    client = TestClient(app, base_url="http://127.0.0.1", headers=AUTH)

    response = client.post("/v0/capsules/bulk-delete", json={"run_ids": ["cap-1", "cap-2"]})

    outcomes = [(r["outcome"], r.get("code")) for r in response.json()["results"]]
    assert outcomes == [("deleted", None), ("held", "legal_hold_active")], response.text
    assert [c.is_dir() for c in capsules] == [False, True]
