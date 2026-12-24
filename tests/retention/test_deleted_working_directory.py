"""A process whose working directory was removed still runs, and refuses deletes.

The legacy hold root is ``./.novafabric/registries``: with no working directory it
cannot be located, which is not "no holds there".
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from novafabric.retention import holds
from novafabric.server import capsule_delete

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows does not remove a working directory"
)

RUN = "run-1"


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "home").mkdir()
    (tmp_path / "cwd").mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    for name in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_DB_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path / "cwd")
    return tmp_path


def _capsule(store: Path) -> Path:
    capsule = store / RUN
    capsule.mkdir(parents=True)
    manifest = {"run_id": RUN, "created_at": "2020-01-01T00:00:00+00:00"}
    (capsule / "capsule.yaml").write_text(json.dumps(manifest))
    return capsule


def test_a_delete_refuses_when_the_working_directory_is_gone(base: Path) -> None:
    store = base / "home" / "capsules"
    capsule = _capsule(store)
    os.rmdir(base / "cwd")

    with pytest.raises(capsule_delete.DeleteBlockedError) as refused:
        capsule_delete.check_deletable(store, RUN)

    assert refused.value.code == "legal_hold_active"
    assert capsule.is_dir()


def test_the_worm_and_policy_checks_refuse_on_their_own(base: Path) -> None:
    store = base / "home" / "capsules"
    _capsule(store)
    os.rmdir(base / "cwd")

    for check, code in (
        (lambda: capsule_delete.active_worm_hold(store, RUN), "worm_state_unavailable"),
        (lambda: capsule_delete.registry_policies(store), "retention_policy_unavailable"),
    ):
        with pytest.raises(capsule_delete.DeleteBlockedError) as refused:
            check()
        assert refused.value.code == code
        assert "working directory" in str(refused.value)


@pytest.mark.parametrize("store", [Path("capsules"), Path(".")])
def test_hold_locations_of_a_relative_store_do_not_fail(base: Path, store: Path) -> None:
    os.rmdir(base / "cwd")

    locations = holds.HoldLocations(store)

    assert holds.active_hold_ids(extra_roots=locations)


def test_the_server_starts_and_refuses_the_delete(base: Path) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from novafabric.server import deps
    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig

    store = base / "home" / "capsules"
    capsule = _capsule(store)
    config = ServerConfig(db_path=str(base / "home" / "registry.db"))
    config.local_token = "t"
    os.rmdir(base / "cwd")

    app = create_app(config)
    app.dependency_overrides[deps.get_capsule_dir] = lambda: store
    client = TestClient(
        app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer t"}
    )
    response = client.delete(f"/v0/capsules/{RUN}")

    assert client.get("/health").status_code == 200
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "legal_hold_active"
    assert capsule.is_dir()
