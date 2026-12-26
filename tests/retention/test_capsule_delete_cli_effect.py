"""``nova capsule delete`` reports and audits only a deletion that happened.

Attack (adversarial review, 2026-10-22): with an indefinite legal hold on the
registry, ``nova capsule delete <id> --registry default --force`` printed
"Deleted capsule", exited 0 and appended a ``capsule.delete`` audit event -- and
removed nothing from disk. ``--force`` (documented as "skip the retention check")
also skipped the hold check, and the retention policy was read from a path
relative to the shell's working directory.

Pinned here:

* holds always win, ``--force`` included, and in every registry (the governed
  delete core's rule: holds are registry-global);
* success is printed and ``capsule.delete`` audited only after the capsule
  directory is actually gone (the governed ``execute_delete`` core);
* a missing capsule is an error, not a success;
* the retention policy is read from ``$NOVAFABRIC_HOME/registries/<r>/`` and the
  legacy ``./.novafabric/registries/<r>/``; ``--force`` skips only its retention
  window, never ``deletion_mode: prohibited``.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge, node_from_edge_dict
from novafabric.retention.holds import place_hold
from novafabric.server import capsule_delete as core

runner = CliRunner()
RUN = "01M5JDD2Y0VKD0XK5YZ4CZNND8"


class WS:
    def __init__(self, tmp_path: Path) -> None:
        self.home = tmp_path / "home"
        self.cwd = tmp_path / "cwd"
        self.capsules = self.home / "capsules"
        self.audit = tmp_path / "audit.jsonl"

    def capsule(self, run_id: str = RUN) -> Path:
        d = self.capsules / run_id
        d.mkdir(parents=True, exist_ok=True)
        (d / "capsule.yaml").write_text(f"run_id: {run_id}\n")
        return d

    def audit_events(self) -> list[str]:
        if not self.audit.exists():
            return []
        return [
            json.loads(line)["event_type"]
            for line in self.audit.read_text().splitlines()
            if line.strip()
        ]

    def policy(self, root: Path, registry: str, body: str) -> None:
        d = root / "registries" / registry
        d.mkdir(parents=True, exist_ok=True)
        (d / "retention-policy.yaml").write_text(body)


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> WS:
    w = WS(tmp_path)
    w.cwd.mkdir()
    monkeypatch.chdir(w.cwd)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(w.home))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(w.audit))
    return w


def _delete(*extra: str, registry: str = "default") -> object:
    res = runner.invoke(app, ["capsule", "delete", RUN, "--registry", registry, *extra])
    assert isinstance(res.exception, SystemExit) or res.exception is None, res.exception
    return res


def test_force_under_a_hold_is_refused_and_not_reported_as_deleted(ws: WS) -> None:
    cap = ws.capsule()
    place_hold("default", "litigation", actor="legal")
    res = _delete("--force")
    assert res.exit_code == 1, res.output
    assert "Deleted" not in res.output
    assert "legal hold" in res.output
    assert cap.is_dir()
    assert "capsule.delete" not in ws.audit_events()


def test_a_hold_on_another_registry_still_blocks(ws: WS) -> None:
    """Naming an unheld registry is not a way around a hold (holds are registry-global)."""
    cap = ws.capsule()
    place_hold("litigation-a", "litigation", actor="legal")
    res = _delete(registry="unheld")
    assert res.exit_code == 1, res.output
    assert cap.is_dir()


def test_force_with_an_unreadable_worm_db_is_refused(ws: WS) -> None:
    """Unknown WORM state is not "unlocked" (ADR-0318), ``--force`` included."""
    cap = ws.capsule()
    reg = ws.home / "registries" / "default"
    reg.mkdir(parents=True)
    (reg / "worm.db").write_bytes(b"not a sqlite database")
    res = _delete("--force")
    assert res.exit_code == 1, res.output
    assert "worm_state_unavailable" in res.output
    assert "Deleted" not in res.output
    assert cap.is_dir()
    assert "capsule.delete" not in ws.audit_events()


def test_a_successful_delete_removes_the_capsule(ws: WS) -> None:
    cap = ws.capsule()
    res = _delete()
    assert res.exit_code == 0, res.output
    assert "Deleted capsule" in res.output
    assert not cap.exists()
    assert ws.audit_events().count("capsule.delete") == 1


def test_a_missing_capsule_is_an_error_not_a_success(ws: WS) -> None:
    res = _delete()
    assert res.exit_code == 1, res.output
    assert "Deleted" not in res.output
    assert "not found" in res.output
    assert "capsule.delete" not in ws.audit_events()


_WINDOW = "registry: default\nretention_days: 3650\ndeletion_mode: defensible\nlegal_hold_ids: []\n"
_PROHIBITED = "registry: default\nretention_days: 1\ndeletion_mode: prohibited\nlegal_hold_ids: []\n"


def test_policy_under_nova_home_is_enforced(ws: WS) -> None:
    cap = ws.capsule()
    ws.policy(ws.home, "default", _WINDOW)
    res = _delete()
    assert res.exit_code == 1, res.output
    assert "retention window" in res.output
    assert cap.is_dir()
    # --force skips the retention window, and only that.
    res = _delete("--force")
    assert res.exit_code == 0, res.output
    assert not cap.exists()


def test_legacy_cwd_policy_is_still_read(ws: WS) -> None:
    cap = ws.capsule()
    ws.policy(ws.cwd / ".novafabric", "default", _WINDOW)
    res = _delete()
    assert res.exit_code == 1, res.output
    assert cap.is_dir()


def test_force_does_not_override_deletion_prohibited(ws: WS) -> None:
    cap = ws.capsule()
    ws.policy(ws.home, "default", _PROHIBITED)
    res = _delete("--force", "--age-days", "100")
    assert res.exit_code == 1, res.output
    assert "prohibited" in res.output
    assert cap.is_dir()


def _index(ws: WS) -> None:
    """Lineage and metadata rows for RUN and a second run sharing one asset."""
    with LineageStore() as store:
        for run_id, own in ((RUN, "needle-asset"), ("cap-kept", "kept-asset")):
            edges = [
                LineageEdge(
                    edge_type="consumed",
                    source={"kind": "run", "run_id": run_id},
                    target={"kind": "asset", "registry": "local", "asset_ref": asset},
                    confidence="observed",
                    capsule_run_id=run_id,
                )
                for asset in (own, "shared-asset")
            ]
            nodes = [node_from_edge_dict(d) for e in edges for d in (e.source, e.target)]
            store.replace_capsule_lineage(nodes, edges, run_id)
    with sqlite3.connect(ws.home / "metadata.db") as meta:
        meta.execute("CREATE TABLE runs (run_id TEXT, tenant_id TEXT)")
        meta.executemany("INSERT INTO runs VALUES (?, 't')", [(RUN,), ("cap-kept",)])
    meta.close()


def _rows(ws: WS) -> tuple[set[str], set[str], set[str]]:
    """(runs with lineage edges, lineage node refs, metadata run ids)."""
    with sqlite3.connect(ws.home / "registry.db") as conn:
        edges = {r[0] for r in conn.execute("SELECT capsule_run_id FROM lineage_edges")}
        refs = {r[0] for r in conn.execute("SELECT ref FROM lineage_nodes")}
    conn.close()
    with sqlite3.connect(ws.home / "metadata.db") as meta:
        runs = {r[0] for r in meta.execute("SELECT run_id FROM runs")}
    meta.close()
    return edges, refs, runs


def test_delete_removes_the_runs_rows_and_keeps_shared_nodes(
    ws: WS, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    monkeypatch.delenv("NOVAFABRIC_METADATA_DB_PATH", raising=False)
    d = ws.capsule()
    _index(ws)

    res = _delete()

    assert res.exit_code == 0, res.output
    assert not d.exists()
    edges, refs, runs = _rows(ws)
    assert edges == runs == {"cap-kept"}
    assert refs == {"cap-kept", "local:kept-asset", "local:shared-asset"}
    for db in ws.home.glob("*.db*"):
        assert b"needle-asset" not in db.read_bytes(), db.name


def test_a_held_delete_leaves_every_derived_row(
    ws: WS, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    monkeypatch.delenv("NOVAFABRIC_METADATA_DB_PATH", raising=False)
    d = ws.capsule()
    _index(ws)
    before = _rows(ws)
    place_hold("legal", "litigation", actor="legal")

    res = _delete("--force")

    assert res.exit_code == 1
    assert d.is_dir()
    assert _rows(ws) == before


def test_delete_keeps_the_capsule_when_its_rows_cannot_be_cleared(
    ws: WS, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVAFABRIC_METADATA_DB_PATH", raising=False)
    d = ws.capsule()
    (ws.home / "metadata.db").write_text("not a database " * 100)

    res = _delete()

    assert res.exit_code == 1
    assert d.is_dir()
    assert "capsule.delete" not in ws.audit_events()


def _unusable_tombstone_dir(ws: WS) -> None:
    (ws.home / ".deleting").write_text("not a directory")


def _pending_tombstone(ws: WS) -> None:
    (ws.home / ".deleting" / f"{RUN}.1.abcd.inconsistent").mkdir(parents=True)


def _unusable_metadata_db(ws: WS) -> None:
    (ws.home / "metadata.db").write_text("not a database " * 100)


@pytest.mark.parametrize(
    "break_it", [_unusable_tombstone_dir, _pending_tombstone, _unusable_metadata_db]
)
def test_a_failed_delete_keeps_the_capsule_and_its_rows(
    ws: WS, monkeypatch: pytest.MonkeyPatch, break_it: Callable[[WS], None]
) -> None:
    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    monkeypatch.delenv("NOVAFABRIC_METADATA_DB_PATH", raising=False)
    d = ws.capsule()
    _index(ws)
    edges, refs, runs = _rows(ws)
    if break_it is _unusable_metadata_db:
        saved = (ws.home / "metadata.db").read_bytes()
    break_it(ws)

    res = _delete()

    assert res.exit_code == 1, res.output
    assert "Deleted" not in res.output
    assert d.is_dir()
    assert "capsule.delete" not in ws.audit_events()
    if break_it is _unusable_metadata_db:
        (ws.home / "metadata.db").write_bytes(saved)
    assert _rows(ws) == (edges, refs, runs)


def _isolated_index(ws: WS, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    monkeypatch.delenv("NOVAFABRIC_METADATA_DB_PATH", raising=False)
    d = ws.capsule()
    _index(ws)
    return d


def test_an_interrupted_delete_keeps_the_capsule_and_its_rows(
    ws: WS, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = _isolated_index(ws, monkeypatch)
    before = _rows(ws)

    def interrupt(*_: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr("novafabric.retention.derived.remove_run_rows", interrupt)
        res = runner.invoke(app, ["capsule", "delete", RUN, "--registry", "default"])

    assert res.exit_code != 0, res.output
    assert "Deleted" not in res.output
    assert d.is_dir()
    assert _rows(ws) == before
    assert not list((ws.home / ".deleting").iterdir())


def _killed_delete(ws: WS, run_id: str = RUN) -> None:
    """Kill a real delete in its index step: no rollback and no cleanup runs."""
    code = (
        "import os, sys; from pathlib import Path; "
        "from novafabric.server import capsule_delete as core; "
        "core.execute_delete(Path(sys.argv[1]), sys.argv[2], None, "
        "drop_rows=lambda: os._exit(9))"
    )
    done = subprocess.run(  # noqa: S603 - our own interpreter and code
        [sys.executable, "-c", code, str(ws.capsules), run_id], check=False
    )
    assert done.returncode == 9
    assert not (ws.capsules / run_id).exists()


def _tombstones(ws: WS) -> list[Path]:
    return [p for p in (ws.home / ".deleting").iterdir() if p.is_dir()]


@pytest.mark.parametrize("suffix", ["", ".inconsistent"])
def test_a_retry_finishes_a_killed_delete(
    ws: WS, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    d = _isolated_index(ws, monkeypatch)
    _killed_delete(ws)
    (tomb,) = _tombstones(ws)
    tomb.rename(tomb.with_name(tomb.name + suffix))

    res = _delete()

    assert res.exit_code == 0, res.output
    assert not d.exists()
    assert _rows(ws)[0] == _rows(ws)[2] == {"cap-kept"}
    assert not list((ws.home / ".deleting").iterdir())


@pytest.mark.parametrize("refusal", ["hold", "seal", "retention"])
def test_a_refused_retry_of_a_killed_delete_puts_the_capsule_aside_again(
    ws: WS, monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    d = _isolated_index(ws, monkeypatch)
    monkeypatch.delenv("NOVAFABRIC_ALLOW_SEALED_DELETE", raising=False)
    if refusal == "seal":
        (d / ".seal").mkdir()
    before = _rows(ws)
    _killed_delete(ws)
    (tomb,) = _tombstones(ws)
    if refusal == "hold":
        place_hold("legal", "litigation", actor="legal")
    elif refusal == "retention":
        ws.policy(ws.home, "default", _WINDOW)

    res = _delete()

    assert res.exit_code == 1, res.output
    assert not d.exists()
    assert _tombstones(ws) == [tomb]
    assert _rows(ws) == before
    # Still marked unfinished, so no later delete reaps the only copy.
    far = time.time() + core.TOMBSTONE_REAP_AFTER_S + 10
    assert core.reap_tombstones(ws.capsules, now=far) == 0
    assert tomb.is_dir()


@pytest.mark.parametrize("ends", ["refused", "dry run"])
def test_a_retry_moves_aside_only_the_folder_it_put_back(
    ws: WS, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    d = _isolated_index(ws, monkeypatch)
    _killed_delete(ws)
    (tomb,) = _tombstones(ws)
    away = ws.home / "moved-away"

    with suppress(RuntimeError):
        with core.interrupted_delete_restored(ws.capsules, RUN, keep=ends == "refused"):
            d.rename(away)
            ws.capsule()  # another folder takes the name during the checks
            if ends == "refused":
                raise RuntimeError(ends)

    assert (d / "capsule.yaml").is_file()
    assert not tomb.exists()
    assert (away / "capsule.yaml").is_file()
    assert not list((ws.home / ".deleting").glob("*"))  # no marker of a folder not there


@pytest.mark.parametrize("sealed", [True, False])
def test_the_residue_of_a_finished_delete_is_never_restored(
    ws: WS, monkeypatch: pytest.MonkeyPatch, sealed: bool
) -> None:
    d = _isolated_index(ws, monkeypatch)
    if sealed:
        (d / ".seal").mkdir()
        monkeypatch.setenv("NOVAFABRIC_ALLOW_SEALED_DELETE", "1")

    def cannot_purge(*_: object, **__: object) -> None:
        raise OSError("unremovable subfolder")

    with monkeypatch.context() as patched:
        patched.setattr("novafabric.server.capsule_delete.shutil.rmtree", cannot_purge)
        assert _delete().exit_code == 0
    monkeypatch.delenv("NOVAFABRIC_ALLOW_SEALED_DELETE", raising=False)
    (residue,) = _tombstones(ws)

    res = _delete()

    assert res.exit_code == 1, res.output
    assert "not found" in res.output
    assert not d.exists()
    assert residue.is_dir()


def test_a_running_delete_is_never_restored(
    ws: WS, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = _isolated_index(ws, monkeypatch)
    seen: list[bool] = []

    def retry_meanwhile() -> None:
        with core.interrupted_delete_restored(ws.capsules, RUN) as restored:
            seen.extend([restored, d.exists()])

    core.execute_delete(ws.capsules, RUN, None, drop_rows=retry_meanwhile)

    assert seen == [False, False]
    assert not d.exists()


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs file permissions")
def test_a_capsule_that_may_not_be_read_is_not_reported_as_absent(
    ws: WS, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without this it is refused earlier: a seal that cannot be looked for counts as one.
    monkeypatch.setenv("NOVAFABRIC_ALLOW_SEALED_DELETE", "1")
    capsule = ws.capsule()
    capsule.chmod(0)
    try:
        with pytest.raises(PermissionError):  # on every Python version
            core.capsule_exists(ws.capsules, RUN)
        res = _delete()
    finally:
        capsule.chmod(0o700)
    assert res.exit_code == 1, res.output
    assert "Permission denied" in res.output and "not found" not in res.output
    assert (capsule / "capsule.yaml").is_file()
    assert "capsule.delete" not in ws.audit_events()


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs file permissions")
def test_the_look_does_not_depend_on_path_exists(
    ws: WS, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``Path.exists`` answers False for a denied look since Python 3.14."""
    capsule = ws.capsule()
    monkeypatch.setattr(Path, "exists", lambda self, **_: os.path.exists(self))
    monkeypatch.setattr(Path, "is_dir", lambda self, **_: os.path.isdir(self))
    capsule.chmod(0)
    try:
        with pytest.raises(PermissionError):
            core.capsule_exists(ws.capsules, RUN)
    finally:
        capsule.chmod(0o700)
    assert not core.capsule_exists(ws.capsules, "no-such-run")


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs file permissions")
@pytest.mark.parametrize("closed", ["capsule", "store"])
def test_a_closed_folder_is_not_called_sealed(ws: WS, closed: str) -> None:
    """It counts as sealed, but nobody saw a seal, and the opt-out for one does not help."""
    capsule = ws.capsule()
    folder = capsule if closed == "capsule" else ws.capsules
    folder.chmod(0)
    try:
        res = _delete()
    finally:
        folder.chmod(0o700)
    shown = " ".join(res.output.split())
    assert res.exit_code == 1, shown
    assert "cannot be looked into (Permission denied), so it counts as sealed" in shown
    assert "is NovaSeal-sealed" not in shown and core.ALLOW_SEALED_ENV not in shown
    assert (capsule / "capsule.yaml").is_file()
    assert "capsule.delete" not in ws.audit_events()


def _link_to_storage_that_is_away(ws: WS) -> None:
    ws.capsules.mkdir(parents=True, exist_ok=True)
    (ws.capsules / RUN).symlink_to(ws.home / "not-mounted")


def _manifest_link_to_nothing(ws: WS) -> None:
    manifest = ws.capsule() / "capsule.yaml"
    manifest.unlink()
    manifest.symlink_to("gone.yaml")


def _stopped_capture(ws: WS) -> None:
    capsule = ws.capsule()
    (capsule / "capsule.yaml").rename(capsule / "redaction_manifest.json")


@pytest.mark.parametrize(
    "there", [_link_to_storage_that_is_away, _manifest_link_to_nothing, _stopped_capture]
)
def test_a_folder_without_a_manifest_to_read_is_not_reported_as_absent(
    ws: WS, there: Callable[[WS], None]
) -> None:
    """The retention sweep counts each of these as a capsule that cannot be read."""
    there(ws)
    res = _delete()
    shown = " ".join(res.output.split())
    assert res.exit_code == 1, shown
    assert "not found" not in shown
    assert f"{ws.capsules / RUN} is there, but has no capsule.yaml that can be read" in shown
    assert os.path.lexists(ws.capsules / RUN)
    assert "capsule.delete" not in ws.audit_events()
