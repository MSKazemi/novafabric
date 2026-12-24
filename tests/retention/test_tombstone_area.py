"""The delete tombstone areas: who may name them, follow them or read them.

A capsule dir that is its own mount keeps capsules being erased under its reserved
state directory. Nothing may be stored under that name, a link there is never
followed, and no backup or scan reads what is in it.
"""

from __future__ import annotations

import base64
import errno
import json
import os
import shlex
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric._safe_path import in_store_tombstones, is_reserved_store_name
from novafabric.cli.main import app
from novafabric.server import capsule_delete


def _capsule(store: Path, run_id: str) -> Path:
    capsule = store / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    return capsule


def _erased(store: Path) -> Path:
    """A capsule left in the in-store tombstone area, holding a subject's manifest."""
    tomb = store / ".novafabric" / "deleting" / "gone.1.abcd"
    tomb.mkdir(parents=True)
    (tomb / "capsule.yaml").write_text("run_id: gone\n")
    (tomb / "redaction_manifest.json").write_text(
        json.dumps({"capsule_id": "gone", "entries": []})
    )
    return tomb


def _sibling_refuses(monkeypatch: pytest.MonkeyPatch, store: Path, code: int) -> None:
    real = Path.mkdir

    def mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        if self == store.parent / ".deleting":
            raise OSError(code, os.strerror(code))
        real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)


@pytest.mark.parametrize("name", [".novafabric", ".NovaFabric", ".deleting", ".DELETING"])
def test_the_reserved_names_are_refused_at_import(tmp_path: Path, name: str) -> None:
    from novafabric.import_blob.service import _unsafe_capsule_id_errors

    manifest = SimpleNamespace(members=[SimpleNamespace(capsule_id=name, content_hash="x")])

    errors = _unsafe_capsule_id_errors(manifest, tmp_path)  # type: ignore[arg-type]

    assert is_reserved_store_name(name)
    assert errors == [f"member {name!r}: the name is reserved"]


def test_a_capsule_already_stored_as_deleting_is_an_ordinary_one(tmp_path: Path) -> None:
    store = tmp_path / "capsules"
    old = _capsule(store, ".deleting")
    (old / "other.1.abcd.inconsistent").mkdir()
    _capsule(store, "other")

    capsule_delete.execute_delete(store, "other", None)
    capsule_delete.execute_delete(store, ".deleting", None)

    assert list(store.iterdir()) == []
    assert not capsule_delete.is_valid_run_id(".NovaFabric")


@pytest.mark.parametrize("code", [errno.EROFS, errno.EACCES])
def test_an_unwritable_sibling_uses_the_state_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    store = tmp_path / "capsules"
    _capsule(store, "run-1")
    _sibling_refuses(monkeypatch, store, code)
    seen: list[str] = []

    capsule_delete.execute_delete(
        store,
        "run-1",
        None,
        drop_rows=lambda: seen.extend(
            p.name.split(".")[0]
            for p in (store / ".novafabric" / "deleting").iterdir()
            if p.is_dir()
        ),
    )

    assert seen == ["run-1"]
    assert list(store.iterdir()) == []


@pytest.mark.parametrize("link", [".novafabric", "deleting", "sibling"])
def test_a_linked_tombstone_directory_is_never_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, link: str
) -> None:
    store = tmp_path / "capsules"
    _capsule(store, "run-1")
    outside = tmp_path / "outside"
    victim = outside / "deleting" / "victim.1.abcd"
    victim.mkdir(parents=True)
    if link == ".novafabric":
        (store / ".novafabric").symlink_to(outside)
    elif link == "deleting":
        (store / ".novafabric").mkdir()
        (store / ".novafabric" / "deleting").symlink_to(outside / "deleting")
    else:
        (tmp_path / ".deleting").symlink_to(outside / "deleting")
    if link != "sibling":
        _sibling_refuses(monkeypatch, store, errno.EROFS)

    assert capsule_delete.reap_tombstones(store) == 0
    assert capsule_delete.leftover_tombstones(store) == []
    with pytest.raises(capsule_delete.DeleteFailedError, match="symbolic link"):
        capsule_delete.execute_delete(store, "run-1", None)

    assert (store / "run-1").is_dir()
    assert list((outside / "deleting").iterdir()) == [victim]


def test_no_reader_of_the_store_sees_what_is_being_erased(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.backup.create import _copy_capsules
    from novafabric.cli.migrate_schema import migrate_capsule_dir
    from novafabric.cli.pii_erase import _find_capsule_ids_for_subject
    from novafabric.compliance.audit.engine import AuditEngine
    from novafabric.kg.consumer import _walk_no_follow
    from novafabric.pii.erasure_audit import subject_audit_ref
    from novafabric.pii.status import _resolve_capsule

    store = tmp_path / "capsules"
    _capsule(store, "kept")
    (store / ".novafabric").mkdir()
    (store / ".novafabric" / "masking.yaml").write_text("masking: {}\n")
    monkeypatch.setenv("NOVA_PII_PEPPER", "test-" + "pepper")
    entry = {"subject_id_hmac": subject_audit_ref("someone")}
    (_erased(store) / "redaction_manifest.json").write_text(
        json.dumps({"capsule_id": "gone", "entries": [entry]})
    )

    omitted: list[str] = []
    copied = _copy_capsules(store, tmp_path / "stage", "capsules", omitted)
    walked = [p.relative_to(store).as_posix() for p in _walk_no_follow(store)]
    migrated = migrate_capsule_dir(store, dry_run=True, backup=False)
    audit = AuditEngine.__new__(AuditEngine)
    audit._capsule_paths, audit._capsules_dir = None, store

    assert sorted(copied) == [".novafabric/masking.yaml", "kept/capsule.yaml"]
    assert omitted == []  # an erasure in progress is not a "left out" row
    assert not any("deleting" in p for p in walked)
    assert _find_capsule_ids_for_subject("someone", store) == []
    assert [r.capsule_id for r in migrated.results] == ["kept"]
    assert [p.name for p in audit._find_capsules()] == ["kept"]
    with pytest.raises(Exception, match="gone"):
        _resolve_capsule("gone", store)
    assert in_store_tombstones(Path(".NovaFabric/Deleting/x"))


@pytest.mark.parametrize(("name", "status"), [(".deleting", 404), (".novafabric", 400)])
def test_the_dashboard_delete_of_a_reserved_name_is_not_a_server_error(
    tmp_path: Path, name: str, status: int
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    store = tmp_path / "runs"
    store.mkdir()
    server = create_app(
        capsule_dir=store, token="t", db_path=tmp_path / "registry.db", static_dir=None
    )
    headers = {"host": "127.0.0.1:4321", "Authorization": "Bearer t"}

    with TestClient(server) as client:
        assert client.delete(f"/api/runs/{name}", headers=headers).status_code == status


def test_a_signed_capsule_waits_for_the_binding_window_of_its_signed_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    (home / "registries" / "prod").mkdir(parents=True)
    (home / "registries" / "prod" / "retention-policy.yaml").write_text(
        "registry: prod\nretention_days: 30\nbindings:\n"
        "  - {id: old, match: {tag: trade}, window: P90D, action: purge}\n"
    )
    capsule = home / "capsules" / "cap-signed"
    (capsule / ".seal").mkdir(parents=True)
    (capsule / "capsule.json").write_text(
        json.dumps(
            {
                "run_id": "cap-signed",
                "created_at": "2020-01-01T00:00:00+00:00",
                "metadata": {"tags": "trade"},
            }
        )
    )
    signed = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    payload = json.dumps({"run_id": "cap-signed", "created_at": signed}).encode()
    (capsule / ".seal" / "manifest.dsse").write_text(
        json.dumps(
            {
                "payload": base64.b64encode(payload).decode(),
                "payloadType": "application/vnd.novafabric.capsule+json",
                "signatures": [],
            }
        )
    )

    result = CliRunner().invoke(
        app,
        ["retention", "apply", "-r", "prod", "--yes", "--json", "--include-sealed"],
        catch_exceptions=False,
    )

    assert capsule.is_dir()
    assert [r["reason"] for r in json.loads(result.stdout)["held"]] == [
        "window_not_due_by_signed_date"
    ]


def test_the_leftover_of_a_failed_purge_keeps_failing_the_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    store = tmp_path / "home" / "capsules"
    store.mkdir(parents=True)
    residue = store.parent / ".deleting" / "gone.1.abcd"  # no marker: past its commit
    residue.mkdir(parents=True)
    command = ["retention", "apply", "-r", "prod", "--yes"]

    first = CliRunner().invoke(app, command)
    second = CliRunner().invoke(app, command)
    dry = CliRunner().invoke(app, [*command, "--dry-run"])

    assert (first.exit_code, second.exit_code, dry.exit_code) == (1, 1, 0)
    assert str(residue) in second.stderr.replace("\n", "")


def test_the_same_names_deeper_in_a_capsule_are_ordinary_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.backup.create import _copy_capsules
    from novafabric.cli.pii_erase import _find_capsule_ids_for_subject
    from novafabric.kg.consumer import _walk_no_follow
    from novafabric.pii.erasure_audit import subject_audit_ref

    store = tmp_path / "capsules"
    nested = _capsule(store, "kept") / "inputs" / ".novafabric" / "deleting"
    nested.mkdir(parents=True)
    (nested / "data.txt").write_text("a workload's own file")
    monkeypatch.setenv("NOVA_PII_PEPPER", "test-" + "pepper")
    entry = {"subject_id_hmac": subject_audit_ref("someone")}
    (nested / "redaction_manifest.json").write_text(
        json.dumps({"capsule_id": "kept", "entries": [entry]})
    )
    wanted = "kept/inputs/.novafabric/deleting/data.txt"

    assert wanted in _copy_capsules(store, tmp_path / "stage", "capsules", [])
    walked = [p.relative_to(store).as_posix() for p in _walk_no_follow(store)]
    assert wanted.rsplit("/", 1)[0] in walked  # the walk yields directories
    assert _find_capsule_ids_for_subject("someone", store) == ["kept"]


def test_a_backup_says_which_only_copy_it_left_out(tmp_path: Path) -> None:
    from novafabric.backup.create import create_backup

    home = tmp_path / "home"
    store = home / "capsules"
    _capsule(store, "kept")
    sqlite3.connect(home / "registry.db").close()
    stranded = store / ".novafabric" / "deleting" / "only.1.abcd.inconsistent"
    stranded.mkdir(parents=True)
    (stranded / "capsule.yaml").write_text("run_id: only\n")

    def rows(name: str) -> list[tuple[str, str]]:
        manifest = create_backup(tmp_path / name, home=home).manifest
        return [
            (c.status, c.detail or "")
            for c in manifest.coverage
            if c.component == "capsules-failed-delete"
        ]

    ((status, detail),) = rows("a.tar.gz")
    assert status == "skipped"
    assert str(stranded) in detail
    shutil.rmtree(stranded)
    assert rows("b.tar.gz") == []


@pytest.mark.parametrize("purge_fails", [False, True])
def test_a_sweep_during_a_purge_reports_no_leftover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, purge_fails: bool
) -> None:
    store = tmp_path / "capsules"
    _capsule(store, "run-1")
    real = shutil.rmtree
    during: list[list[Path]] = []

    def rmtree(path: Path, *args: Any, **kwargs: Any) -> None:
        during.append(capsule_delete.leftover_tombstones(store))
        if purge_fails:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        real(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", rmtree)
    outcome = capsule_delete.execute_delete(store, "run-1", None)

    assert during == [[]]
    after = [str(p) for p in capsule_delete.leftover_tombstones(store)]
    assert after == ([outcome.residue] if purge_fails else [])


@pytest.mark.skipif(os.name == "nt", reason="an interrupted delete is not resumed there")
@pytest.mark.parametrize("state", ["interrupted", "no-marker", "id-reused"])
def test_the_leftover_warning_advises_only_a_command_that_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    registry = tmp_path / "home" / "registries" / "prod"
    registry.mkdir(parents=True)
    (registry / "retention-policy.yaml").write_text(
        "registry: prod\nretention_days: 30\nbindings:\n"
        "  - {id: old, match: {tag: trade}, window: P90D, action: purge}\n"
    )
    store = tmp_path / "other store" / "capsules"  # not the default one
    store.mkdir(parents=True)
    tomb = store.parent / ".deleting" / "gone.1.abcd"
    tomb.mkdir(parents=True)
    (tomb / "capsule.yaml").write_text(
        "run_id: gone\ncreated_at: '2020-01-01T00:00:00+00:00'\n"
    )
    if state != "no-marker":
        (tomb.parent / f"{tomb.name}.unfinished").touch()
    if state == "id-reused":
        _capsule(store, "gone")  # the command would delete this one instead

    sweep = CliRunner().invoke(
        app, ["retention", "apply", "-r", "prod", "--yes", "--capsule-dir", str(store)]
    )
    warning = sweep.stderr.replace("\n", "")

    assert sweep.exit_code == 1
    assert str(tomb) in warning
    if state != "interrupted":
        assert "nova capsule delete" not in warning
        return
    advised = warning.split("`")[1]
    result = CliRunner().invoke(app, shlex.split(advised)[1:])
    assert result.exit_code == 0, result.output
    assert not tomb.exists()


@pytest.mark.parametrize("spelling", [".", "kept/.."])
def test_a_store_given_as_dot_keeps_its_sibling_area_outside_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    store = tmp_path / "capsules"
    _capsule(store, "kept")
    _capsule(store, "other")
    legacy = _capsule(store, ".deleting") / "data.1.abcd"  # a capsule of that name
    legacy.mkdir()
    monkeypatch.chdir(store)
    given = Path(spelling)

    assert capsule_delete.reap_tombstones(given) == 0
    assert capsule_delete.leftover_tombstones(given) == []
    capsule_delete.execute_delete(given, "other", None)

    assert legacy.is_dir()
    assert not (store / "other").exists()
