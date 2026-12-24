"""A retention purge refuses what the other delete paths refuse, and deletes the same way.

The sweep read only its own ``--registry``'s policies and WORM locks, so it purged a
capsule that another registry's window, ``deletion_mode: prohibited`` or WORM lock
protected; and it removed the directory in place, not through the tombstone path.
The governed index delete (``delete_runs``) checked no retention policy at all.
"""

from __future__ import annotations

import base64
import errno
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.metadata_store.run_delete import check_runs_deletable
from novafabric.registry.runs_cache import ensure_runs_cache
from novafabric.registry.store import get_connection, init_schema
from novafabric.server import capsule_delete
from novafabric.storage._local_worm import LocalWormAdapter

_OWN = (
    "registry: prod\nretention_days: 1\nbindings:\n"
    "  - {id: purge-old, match: {tag: trade}, window: P90D, action: purge}\n"
)


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_id: str = "cap-old") -> Path:
    home = tmp_path / "home"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    (home / "registries" / "prod").mkdir(parents=True)
    (home / "registries" / "prod" / "retention-policy.yaml").write_text(_OWN)
    capsule = home / "capsules" / run_id
    capsule.mkdir(parents=True)
    created = (datetime.now(tz=timezone.utc) - timedelta(days=400)).isoformat()
    manifest = {"run_id": run_id, "created_at": created, "metadata": {"tags": "trade"}}
    (capsule / "capsule.json").write_text(json.dumps(manifest))
    return capsule


def _other_policy(capsule: Path, body: str) -> None:
    registry = capsule.parent.parent / "registries" / "other"
    registry.mkdir(parents=True, exist_ok=True)
    (registry / "retention-policy.yaml").write_text(f"registry: other\n{body}")


def _other_window(capsule: Path) -> None:
    _other_policy(capsule, "retention_days: 3650\n")


def _other_prohibited(capsule: Path) -> None:
    _other_policy(capsule, "retention_days: 0\ndeletion_mode: prohibited\n")


def _other_broken(capsule: Path) -> None:
    _other_policy(capsule, "retention_days: [\n")


def _other_worm(capsule: Path) -> None:
    registry = capsule.parent.parent / "registries" / "other"
    registry.mkdir(parents=True)
    LocalWormAdapter(registry / "worm.db").put(capsule.name, b"x", retention_days=30)


def _apply(*extra: str, code: int = 0) -> dict[str, Any]:
    result = CliRunner().invoke(
        app,
        ["retention", "apply", "-r", "prod", "--yes", "--json", *extra],
        catch_exceptions=False,
    )
    assert result.exit_code == code, result.output
    return dict(json.loads(result.stdout))


@pytest.mark.parametrize("extra", [(), ("--dry-run",)], ids=["apply", "dry-run"])
@pytest.mark.parametrize(
    ("protect", "reason"),
    [
        (_other_window, "retention_window"),
        (_other_prohibited, "deletion_prohibited"),
        (_other_broken, "retention_policy_unavailable"),
        (_other_worm, "worm_hold"),
    ],
    ids=["window", "prohibited", "unreadable-policy", "worm"],
)
def test_another_registry_protects_the_capsule_from_a_purge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    protect: Any,
    reason: str,
    extra: tuple[str, ...],
) -> None:
    capsule = _setup(tmp_path, monkeypatch)
    protect(capsule)

    out = _apply(*extra)

    assert capsule.is_dir()
    assert out["due"] == []
    assert [r["reason"].split(":")[0] for r in out["held"]] == [reason]


def test_a_purge_nothing_refuses_leaves_no_tombstone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch)
    _other_policy(capsule, "retention_days: 1\n")

    out = _apply()

    assert [r["outcome"] for r in out["due"]] == ["applied"]
    assert not capsule.exists()
    assert list((capsule.parent.parent / ".deleting").iterdir()) == []


def test_a_refused_capsule_does_not_use_up_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = _setup(tmp_path, monkeypatch, run_id="cap-a")
    free = locked.parent / "cap-b"
    free.mkdir()
    (free / "capsule.json").write_text(
        (locked / "capsule.json").read_text().replace("cap-a", "cap-b")
    )
    _other_worm(locked)

    _apply("--limit", "1")

    assert locked.is_dir()
    assert not free.exists()


def test_a_failed_removal_keeps_the_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch)

    def cannot_drop(*_args: object, **_kwargs: object) -> None:
        raise OSError("index is read-only")

    monkeypatch.setattr("novafabric.retention.actions.drop_derived_rows", cannot_drop)

    out = _apply(code=1)

    assert capsule.is_dir()
    assert [r["outcome"] for r in out["held"]] == ["error"]


def test_a_killed_purge_is_reported_by_the_next_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch)
    tombs = capsule.parent.parent / ".deleting"
    tombs.mkdir()
    tomb = tombs / f"{capsule.name}.1.abcd"
    capsule.rename(tomb)
    (tombs / f"{tomb.name}.unfinished").touch()

    result = CliRunner().invoke(app, ["retention", "apply", "-r", "prod", "--yes"])

    assert result.exit_code == 1
    assert str(tomb) in result.stderr.replace("\n", "")
    assert capsule_delete.leftover_tombstones(capsule.parent) == [tomb]
    assert tomb.is_dir()


def test_a_purge_erases_no_other_capsules_tombstone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch)
    # Markerless and old, as left by a delete killed under an earlier release.
    other = capsule.parent.parent / ".deleting" / "cap-other.1.abcd"
    other.mkdir(parents=True)
    (other / "capsule.yaml").write_text("run_id: cap-other\n")
    conn = get_connection()
    init_schema(conn)
    ensure_runs_cache(conn)

    _apply(code=1)  # the leftover is reported, not erased

    assert not capsule.exists()
    assert (other / "capsule.yaml").is_file()


def test_a_purge_works_when_the_capsule_directory_is_its_own_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch)
    store = capsule.parent
    real_rename = os.rename

    def rename(src: Any, dst: Any) -> None:
        if str(store) in str(src) and str(store) not in str(dst):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_rename(src, dst)

    monkeypatch.setattr(os, "rename", rename)

    out = _apply()

    assert [r["outcome"] for r in out["due"]] == ["applied"]
    assert not capsule.exists()
    assert not (store / ".novafabric").exists()


def test_an_unreadable_sealed_manifest_counts_as_age_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch)
    (capsule / ".seal").mkdir()
    payload = base64.b64encode(b"not a manifest").decode()
    (capsule / ".seal" / "manifest.dsse").write_text(
        json.dumps({"payload": payload, "payloadType": "x", "signatures": []})
    )

    out = _apply("--include-sealed")

    assert capsule.is_dir()
    assert [r["reason"] for r in out["held"]] == ["window_not_due_by_signed_date"]


@pytest.mark.parametrize(
    ("body", "codes"),
    [
        ("retention_days: 3650\n", ["retention_window_active"]),
        ("retention_days: 0\ndeletion_mode: prohibited\n", ["deletion_prohibited"]),
        ("retention_days: 1\n", []),
    ],
    ids=["window", "prohibited", "expired"],
)
def test_the_index_delete_checks_retention_policies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, codes: list[str]
) -> None:
    run_id = uuid4()
    capsule = _setup(tmp_path, monkeypatch, run_id=str(run_id))
    (capsule / "capsule.json").unlink()
    created = (datetime.now(tz=timezone.utc) - timedelta(days=400)).isoformat()
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\ncreated_at: '{created}'\n")
    (capsule.parent.parent / "registries" / "prod" / "retention-policy.yaml").unlink()
    _other_policy(capsule, body)

    refusals = check_runs_deletable([run_id], capsule_dir=capsule.parent)

    assert [r.code for r in refusals] == codes


def test_a_window_does_not_keep_the_row_of_a_capsule_that_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch)
    _other_window(capsule)

    assert check_runs_deletable([uuid4()], capsule_dir=capsule.parent) == []


@pytest.mark.parametrize(("extra", "code", "label"), [([], 1, "Error"), (["--dry-run"], 0, "Warning")])
def test_an_ambiguous_binding_fails_apply_and_warns_on_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: list[str], code: int, label: str
) -> None:
    capsule = _setup(tmp_path, monkeypatch)
    policy = capsule.parent.parent / "registries" / "prod" / "retention-policy.yaml"
    policy.write_text(
        _OWN + "  - {id: shred-old, match: {tag: trade}, window: P90D, action: crypto-shred}\n"
    )
    result = CliRunner().invoke(app, ["retention", "apply", "-r", "prod", "--yes", *extra])
    assert result.exit_code == code, result.output
    assert f"{label}: 1 item(s)" in result.stderr
    assert capsule.exists()
