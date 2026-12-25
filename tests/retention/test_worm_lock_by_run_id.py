"""A WORM lock protects a capsule whose directory is not named after its run.

A lock is recorded under the run id, and the delete paths looked it up by directory
name only: a capsule of ``run1`` stored in ``dir1`` was deleted while ``run1`` was
locked. Every path now also looks for the manifest's ``run_id``, and refuses while any
lock is active when the manifest does not say which run it has, or names a run other
than the directory: an edited manifest must not release the lock on the earlier run.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.cli.main import app  # noqa: E402
from novafabric.cli.retention import _apply_time_hold_check  # noqa: E402
from novafabric.retention import derived  # noqa: E402
from novafabric.retention.holds import HoldLocations  # noqa: E402
from novafabric.retention.models import (  # noqa: E402
    Decision,
    PlannedDecision,
    RetentionAction,
)
from novafabric.retention.sweep import scan_capsules  # noqa: E402
from novafabric.serve.app import create_app as create_dashboard  # noqa: E402
from novafabric.server import capsule_delete, deps  # noqa: E402
from novafabric.server.app import create_app as create_server  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.storage._local_worm import LocalWormAdapter  # noqa: E402

TOKEN = "local-token-" + "a" * 32
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
OLD = datetime.now(tz=timezone.utc) - timedelta(days=400)
#: Manifests that do not say which run the capsule has; ``None`` is no manifest at all.
UNCLEAR = {
    "missing": None,
    "no-run-id": "status: success\n",
    "damaged": "run_id: run1\nstatus: [\n",
}
ROUTES = ["cli", "dashboard", "v0", "bulk", "bulk-dry-run"]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    for var in ("NOVAFABRIC_DB_PATH", "NOVAFABRIC_METADATA_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        monkeypatch.delenv(var, raising=False)
    return home


def _capsule(home: Path, name: str = "dir1", manifest: str | None = "run_id: run1\n") -> Path:
    capsule = home / "capsules" / name
    capsule.mkdir()
    if manifest is not None:
        (capsule / "capsule.yaml").write_text(manifest)
    return capsule


def _lock(home: Path, run_id: str, db: Path | None = None) -> Path:
    db = db or home / "registries" / "prod" / "worm.db"
    LocalWormAdapter(db).put(run_id, b"x", retention_days=30)
    return db


def _expire(db: Path) -> None:
    past = datetime.now(tz=timezone.utc) - timedelta(days=1)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE worm_capsules SET locked_until = ?", (past.isoformat(),))
    conn.close()


def _refusal(home: Path, name: str = "dir1") -> capsule_delete.DeleteBlockedError:
    with pytest.raises(capsule_delete.DeleteBlockedError) as exc:
        capsule_delete.check_deletable(home / "capsules", name)
    assert exc.value.code == "worm_hold"
    return exc.value


def _delete(home: Path, route: str, name: str = "dir1") -> tuple[bool, str]:
    """Delete *name* by *route*: whether it was accepted, and the text of the answer."""
    if route == "cli":
        done = CliRunner().invoke(
            app,
            ["capsule", "delete", name, "-r", "prod", "--force"],
            env={"COLUMNS": "400"},
            catch_exceptions=False,
        )
        return done.exit_code == 0, done.output
    capsules, db_path = home / "capsules", home / "registry.db"
    if route == "dashboard":
        web = create_dashboard(
            capsule_dir=capsules, token=TOKEN, db_path=db_path, static_dir=None
        )
    else:
        config = ServerConfig.model_validate({"db_path": str(db_path)})
        config.local_token = TOKEN
        web = create_server(config)
        web.dependency_overrides[deps.get_capsule_dir] = lambda: capsules
    with TestClient(web, base_url="http://127.0.0.1:4321") as client:
        if route == "dashboard":
            res = client.delete(f"/api/runs/{name}?force=true", headers=HEADERS)
        elif route == "v0":
            res = client.delete(f"/v0/capsules/{name}", headers=HEADERS)
        else:
            body = {"run_ids": [name], "dry_run": route == "bulk-dry-run"}
            res = client.post("/v0/capsules/bulk-delete", json=body, headers=HEADERS)
            assert res.status_code == 200, res.text
            return res.json()["results"][0]["outcome"] == "deleted", res.text
    assert res.status_code in (200, 409), res.text
    return res.status_code == 200, res.text


@pytest.mark.parametrize("route", ROUTES)
def test_a_lock_on_the_manifest_run_id_refuses_every_delete(home: Path, route: str) -> None:
    capsule = _capsule(home)
    _lock(home, "run1")

    accepted, text = _delete(home, route)

    assert not accepted, text
    assert "worm_hold" in text
    assert (capsule / "capsule.yaml").is_file()


@pytest.mark.parametrize("route", ROUTES)
def test_an_unclear_manifest_refuses_every_delete_while_a_lock_is_active(
    home: Path, route: str
) -> None:
    capsule = _capsule(home, manifest=UNCLEAR["damaged"])
    _lock(home, "run-other")

    accepted, text = _delete(home, route)

    assert not accepted, text
    assert "worm_hold" in text
    if not route.startswith("bulk"):  # a bulk item carries the code only
        assert "does not say which run it has" in text
        assert "Repair the manifest" in text
    assert (capsule / "capsule.yaml").is_file()


@pytest.mark.parametrize("route", ROUTES)
def test_a_lock_on_another_run_does_not_block_a_healthy_capsule(home: Path, route: str) -> None:
    capsule = _capsule(home, manifest="run_id: dir1\n")
    _lock(home, "run-other")

    accepted, text = _delete(home, route)

    assert accepted, text
    assert capsule.exists() == (route == "bulk-dry-run")


@pytest.mark.parametrize("route", ROUTES)
def test_an_edited_manifest_of_a_renamed_capsule_is_held_by_any_active_lock(
    home: Path, route: str
) -> None:
    capsule = _capsule(home)  # run1, stored as dir1
    _lock(home, "run1")
    (capsule / "capsule.yaml").write_text("run_id: run2\n")

    accepted, text = _delete(home, route)

    assert not accepted, text
    assert "worm_hold" in text
    if not route.startswith("bulk"):  # a bulk item carries the code only
        assert "not the directory name" in text
    assert (capsule / "capsule.yaml").is_file()


def test_the_refusal_names_the_run_of_a_renamed_capsule(home: Path) -> None:
    _capsule(home, manifest="run_id: run2\n")
    _lock(home, "run1")

    refusal = _refusal(home)

    assert "'run2'" in str(refusal) and "'dir1'" in str(refusal)
    assert refusal.details["run_id_known"] is False
    assert "locked_run_id" not in refusal.details


@pytest.mark.parametrize("manifest", ["run_id: run2\n", *UNCLEAR.values()])
def test_without_an_active_lock_any_manifest_is_deletable(
    home: Path, manifest: str | None
) -> None:
    _capsule(home, manifest=manifest)

    capsule_delete.check_deletable(home / "capsules", "dir1")  # does not raise


def test_the_refusal_names_the_locked_run(home: Path) -> None:
    _capsule(home)
    _lock(home, "run1")

    refusal = _refusal(home)

    assert "'run1'" in str(refusal) and "'dir1'" in str(refusal)
    assert refusal.details["locked_run_id"] == "run1"


def test_a_lock_on_the_directory_name_still_refuses(home: Path) -> None:
    _capsule(home)
    _lock(home, "dir1")

    assert set(_refusal(home).details) == {"locked_until"}


@pytest.mark.parametrize("manifest", list(UNCLEAR.values()), ids=list(UNCLEAR))
def test_a_manifest_that_does_not_say_its_run_is_held_by_any_active_lock(
    home: Path, manifest: str | None
) -> None:
    _capsule(home, manifest=manifest)
    _lock(home, "run-other")

    assert _refusal(home).details["run_id_known"] is False


@pytest.mark.parametrize(
    "manifest", ["run_id: run1\n", *UNCLEAR.values()], ids=["renamed", *UNCLEAR]
)
def test_an_expired_lock_does_not_block(home: Path, manifest: str | None) -> None:
    _capsule(home, manifest=manifest)
    _expire(_lock(home, "run1"))

    capsule_delete.check_deletable(home / "capsules", "dir1")  # does not raise


def test_a_legal_hold_on_the_locked_run_outlives_its_date(home: Path) -> None:
    _capsule(home)
    db = _lock(home, "run1")
    LocalWormAdapter(db).lock("run1", "lh-1")
    _expire(db)

    assert _refusal(home).details["locked_run_id"] == "run1"


def test_the_manifest_is_read_only_while_a_lock_is_active(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[Path] = []
    real = derived.graph_entry

    def counted(path: Path) -> derived.GraphEntry:
        reads.append(path)
        return real(path)

    monkeypatch.setattr(derived, "graph_entry", counted)
    capsule = _capsule(home, manifest="run_id: dir1\n")
    capsules = home / "capsules"

    assert capsule_delete.worm_locked_until(capsules, "dir1") is None  # no worm.db
    db = _lock(home, "run-other")
    _expire(db)
    assert capsule_delete.worm_locked_until(capsules, "dir1") is None  # expired only
    assert reads == []

    LocalWormAdapter(db).put("run-active", b"x", retention_days=30)
    assert capsule_delete.worm_locked_until(capsules, "dir1") is None
    assert reads == [capsule]


# ---------------------------------------------------------------------------
# nova retention: the lock may be in a --worm-db that the delete check never reads
# ---------------------------------------------------------------------------


def _due(home: Path, run_id: str | None) -> Path:
    """A capsule in ``dir1`` that the policy purges."""
    policy = home / "registries" / "prod" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text(
        "registry: prod\nretention_days: 1\nbindings:\n"
        "  - {id: old, match: {tag: trade}, window: P90D, action: purge}\n"
    )
    capsule = home / "capsules" / "dir1"
    capsule.mkdir()
    data: dict[str, Any] = {"created_at": OLD.isoformat(), "metadata": {"tags": "trade"}}
    if run_id is not None:
        data["run_id"] = run_id
    (capsule / "capsule.json").write_text(json.dumps(data))
    return capsule


def _apply(*extra: str) -> dict[str, Any]:
    args = ["retention", "apply", "-r", "prod", "--yes", "--json", *extra]
    done = CliRunner().invoke(app, args, catch_exceptions=False)
    assert done.exit_code == 0, done.output
    return dict(json.loads(done.stdout))


@pytest.mark.parametrize("dry_run", [False, True], ids=["apply", "dry-run"])
@pytest.mark.parametrize("named", [False, True], ids=["registry-db", "worm-db-option"])
def test_a_purge_of_an_unclear_capsule_is_skipped_while_a_lock_is_active(
    home: Path, tmp_path: Path, named: bool, dry_run: bool
) -> None:
    capsule = _due(home, run_id=None)
    db = _lock(home, "run-other", tmp_path / "named.db" if named else None)
    extra = (["--worm-db", str(db)] if named else []) + (["--dry-run"] if dry_run else [])

    out = _apply(*extra)

    assert out["due"] == []
    [held] = out["held"]
    assert held["reason"].startswith("worm_hold: ")
    assert "does not say which run it has" in held["reason"]
    assert capsule.is_dir()


def test_a_purge_finds_the_lock_by_the_run_id_of_capsule_yaml(home: Path, tmp_path: Path) -> None:
    """The sweep reads ``capsule.json`` first; the purge goes by ``capsule.yaml``."""
    capsule = _due(home, run_id="dir1")
    (capsule / "capsule.yaml").write_text("run_id: run1\n")
    db = _lock(home, "run1", tmp_path / "named.db")

    out = _apply("--worm-db", str(db))

    assert [r["reason"] for r in out["held"]] == ["worm_hold"]
    assert capsule.is_dir()


def test_a_healthy_capsule_is_purged_while_another_run_is_locked(home: Path) -> None:
    capsule = _due(home, run_id="dir1")
    _lock(home, "run-other")

    assert [r["outcome"] for r in _apply()["due"]] == ["applied"]
    assert not capsule.exists()


def test_a_lock_placed_after_planning_is_found_by_the_manifest_run_id(home: Path) -> None:
    capsule = _capsule(home, manifest=f"run_id: run1\ncreated_at: {OLD.isoformat()}\n")
    [item] = scan_capsules(capsule.parent).items  # as a plan reads it
    decision = PlannedDecision(
        item=item,
        binding_id="old",
        matched_binding_ids=["old"],
        action=RetentionAction.PURGE,
        due_at=OLD,
        decision=Decision.DUE,
    )
    check = _apply_time_hold_check(
        "prod", HoldLocations(home / "capsules"), None, lambda: None
    )
    assert check(decision) is None

    _lock(home, "run1")

    assert check(decision) == "worm_hold"


def test_explain_shows_the_lock_that_would_stop_the_purge(home: Path) -> None:
    _due(home, run_id=None)
    _lock(home, "run-other")
    args = ["retention", "explain", "dir1", "-r", "prod"]

    done = CliRunner().invoke(app, args, env={"COLUMNS": "400"}, catch_exceptions=False)

    assert done.exit_code == 0, done.output
    assert "WORM locked until:" in done.output
    assert "does not say which run it has" in done.output
