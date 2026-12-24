"""A delete on a full volume: refused whole, or done and on record. Never in between.

The audit entry is written last, when the capsule is gone. With the audit log on a full
volume ``nova capsule delete`` and ``nova retention apply`` erased the capsule, ended in a
traceback and left no entry. A full registry volume ended in a traceback too.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric._storage_full import caused_by_full_volume, is_full_volume
from novafabric.audit import AuditLog, audit_room
from novafabric.audit import _room as room_module
from novafabric.audit._log import AuditLogSealedError
from novafabric.cli.main import app
from novafabric.retention import actions
from novafabric.retention.holds import place_hold
from novafabric.retention.models import PURGE_RESIDUE_REASON
from novafabric.retention.sweep import EXPIRED_MARKER
from novafabric.serve import audit as serve_audit
from novafabric.serve.app import create_app as create_dashboard
from novafabric.server import capsule_delete, capsule_index

runner = CliRunner()
OLD = datetime.now(tz=timezone.utc) - timedelta(days=400)
ADVICE = "The volume is full."
TOKEN = "t" * 43

_POLICY = """
version: 1
registry: prod
retention_days: 30
deletion_mode: defensible
include_capture_capsules: true
bindings:
  - id: old
    match:
      age: P30D
    window: P90D
    action: {action}
"""


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """NOVAFABRIC_HOME with the capsules ``a`` and ``b``, both due; the log is elsewhere."""
    root = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(root))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "log" / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    for run_id in ("a", "b"):
        capsule = root / "capsules" / run_id
        (capsule / "outputs").mkdir(parents=True)
        manifest = {"run_id": run_id, "created_at": OLD.isoformat(), "status": "success"}
        (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
        (capsule / "outputs" / "out.bin").write_bytes(b"x" * 100)
    _policy(root, "purge")
    return root


def _policy(root: Path, action: str) -> None:
    path = root / "registries" / "prod" / "retention-policy.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_POLICY.format(action=action))


def _full(*_args: Any, **_kwargs: Any) -> Any:
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


def _sqlite_full(code: int = sqlite3.SQLITE_FULL) -> sqlite3.OperationalError:
    exc = sqlite3.OperationalError("disk I/O error")
    exc.sqlite_errorcode = code
    return exc


def _no_room(monkeypatch: pytest.MonkeyPatch) -> None:
    """The volume of every audit log is full: neither the room nor an entry fits."""
    monkeypatch.setattr(room_module, "_write_all", _full)
    monkeypatch.setattr(AuditLog, "append", _full)
    monkeypatch.setattr(serve_audit, "append", _full)


def _is_whole(home: Path, run_id: str) -> bool:
    capsule = home / "capsules" / run_id
    return (capsule / "capsule.yaml").is_file() and (capsule / "outputs" / "out.bin").is_file()


def _nothing_aside(home: Path) -> bool:
    area = home / ".deleting"
    return not area.exists() or list(area.iterdir()) == []


def _delete(*extra: str) -> Any:
    return runner.invoke(
        app, ["capsule", "delete", "a", "--registry", "prod", "--age-days", "400", *extra]
    )


def _apply() -> Any:
    return runner.invoke(app, ["retention", "apply", "-r", "prod", "--yes"])


def _stopped_cleanly(result: Any) -> None:
    assert result.exit_code == 1, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)


def _record_in(output: str) -> dict[str, Any]:
    line = next(line for line in output.splitlines() if "Keep this record of it: " in line)
    record: dict[str, Any] = json.loads(line.split("Keep this record of it: ", 1)[1])
    return record


# ---------- which error means "full" ----------


@pytest.mark.parametrize(
    ("exc", "full"),
    [
        (OSError(errno.ENOSPC, "x"), True),
        (OSError(errno.EDQUOT, "x"), True),
        (OSError(errno.EIO, "x"), False),
        (_sqlite_full(), True),
        (_sqlite_full(4874), True),  # SQLITE_IOERR_SHMSIZE: what a WAL database answers
        (_sqlite_full(sqlite3.SQLITE_IOERR), False),
        (ValueError("x"), False),
        (None, False),
    ],
)
def test_a_full_volume_is_told_from_other_errors(exc: BaseException | None, full: bool) -> None:
    assert is_full_volume(exc) is full
    outer = RuntimeError("outer")
    outer.__cause__ = exc
    assert is_full_volume(outer) is False
    assert caused_by_full_volume(outer) is full


# ---------- the room ----------


def test_the_room_is_real_space_and_leaves_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[int] = []
    real = room_module._write_all

    def watch(fd: int, data: bytes) -> None:
        real(fd, data)
        held.append(os.fstat(fd).st_size)

    monkeypatch.setattr(room_module, "_write_all", watch)
    log = tmp_path / "new" / "audit.jsonl"
    with audit_room(log):
        assert held == [room_module.ROOM_BYTES]
        assert list(log.parent.iterdir()) == []  # it has no name: a kill leaves nothing
    assert list(log.parent.iterdir()) == []


def test_no_room_names_the_log_and_closes_what_it_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(room_module, "_write_all", _full)
    before = len(os.listdir("/proc/self/fd")) if Path("/proc/self/fd").is_dir() else 0
    with pytest.raises(OSError, match="audit.jsonl") as caught, audit_room(
        tmp_path / "audit.jsonl"
    ):
        pytest.fail("the block ran")
    assert caught.value.errno == errno.ENOSPC
    if before:
        assert len(os.listdir("/proc/self/fd")) == before


@pytest.mark.parametrize("there", [True, False])
def test_a_log_in_a_directory_that_takes_no_file_is_enough(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, there: bool
) -> None:
    """An operator may allow writing to the log alone; without a log nothing can be written."""

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))

    monkeypatch.setattr(room_module.tempfile, "TemporaryFile", refuse)
    log = tmp_path / "audit.jsonl"
    if there:
        log.write_text("")
        with audit_room(log):
            pass
    else:
        with pytest.raises(FileNotFoundError), audit_room(log):
            pytest.fail("the block ran")


def test_a_log_inside_a_sealed_capsule_has_no_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def sealed(_path: Path) -> None:
        raise AuditLogSealedError("sealed")

    monkeypatch.setattr(room_module, "refuse_sealed_log", sealed)
    with pytest.raises(AuditLogSealedError), audit_room(tmp_path / "audit.jsonl"):
        pytest.fail("the block ran")


# ---------- nova capsule delete ----------


def test_the_cli_refuses_while_the_audit_log_takes_no_entry(home: Path) -> None:
    with pytest.MonkeyPatch.context() as broken:
        _no_room(broken)
        result = _delete()
    _stopped_cleanly(result)
    assert "was not deleted" in result.output and "No space left" in result.output
    assert ADVICE in result.output
    assert _is_whole(home, "a") and _nothing_aside(home)

    assert _delete().exit_code == 0  # once there is room
    assert not (home / "capsules" / "a").exists()


@pytest.mark.parametrize("code", [sqlite3.SQLITE_FULL, 4874])
def test_the_cli_names_a_full_registry_volume(home: Path, code: int) -> None:
    def refuse(_path: Path | None) -> Any:
        raise _sqlite_full(code)

    with pytest.MonkeyPatch.context() as broken:
        broken.setattr(capsule_index, "open_index", refuse)
        result = _delete()
    _stopped_cleanly(result)
    assert "nothing was deleted" in result.output and ADVICE in result.output
    assert _is_whole(home, "a")


def test_another_registry_error_gets_no_advice_about_space(home: Path) -> None:
    def refuse(_path: Path | None) -> Any:
        raise _sqlite_full(sqlite3.SQLITE_IOERR)

    with pytest.MonkeyPatch.context() as broken:
        broken.setattr(capsule_index, "open_index", refuse)
        result = _delete()
    _stopped_cleanly(result)
    assert "nothing was deleted" in result.output and ADVICE not in result.output


def test_a_delete_the_log_then_refuses_prints_its_record(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The room can be taken by another process before the entry is written."""
    monkeypatch.setattr(AuditLog, "append", _full)
    result = _delete()
    _stopped_cleanly(result)
    assert not (home / "capsules" / "a").exists()
    record = _record_in(result.output)
    assert (record["event_type"], record["resource_id"]) == ("capsule.delete", "a")
    assert record["details"]["registry"] == "prod"
    assert "Deleted capsule" not in result.output


def test_a_hold_still_wins_on_a_full_volume(home: Path) -> None:
    place_hold("prod", reason="case", actor="t")
    with pytest.MonkeyPatch.context() as broken:
        _no_room(broken)
        result = _delete("--force")
    _stopped_cleanly(result)
    assert "legal hold" in result.output
    assert _is_whole(home, "a")


# ---------- nova retention apply ----------


def test_the_sweep_refuses_while_the_audit_log_takes_no_entry(home: Path) -> None:
    with pytest.MonkeyPatch.context() as broken:
        _no_room(broken)
        result = _apply()
    _stopped_cleanly(result)
    assert "the sweep stopped" in result.output and ADVICE in result.output
    assert "Keep this record" not in result.output  # nothing was done
    assert _is_whole(home, "a") and _is_whole(home, "b") and _nothing_aside(home)

    assert _apply().exit_code == 0
    assert list((home / "capsules").iterdir()) == []


def test_a_purge_the_log_then_refuses_prints_its_record_and_ends_the_sweep(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(AuditLog, "append", _full)
    result = _apply()
    _stopped_cleanly(result)
    record = _record_in(result.output)
    assert record["outcome"] == "applied"
    left = {p.name for p in (home / "capsules").iterdir()}
    assert left == {"a", "b"} - {record["item_id"]}


def test_a_purge_that_left_bytes_prints_its_record_too(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(AuditLog, "append", _full)
    monkeypatch.setattr(capsule_delete.shutil, "rmtree", _full)
    result = _apply()
    _stopped_cleanly(result)
    record = _record_in(result.output)
    assert record["outcome"] == "error" and record["reason"].startswith(PURGE_RESIDUE_REASON)


def test_a_full_registry_keeps_the_capsules_and_says_what_to_do(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scrubbed: list[bool] = []

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise _sqlite_full()

    def scrub() -> list[str]:
        scrubbed.append(True)
        return []

    monkeypatch.setattr(actions, "drop_derived_rows", refuse)
    monkeypatch.setattr(actions, "scrub", scrub)
    result = _apply()
    _stopped_cleanly(result)
    assert ADVICE in result.output
    assert _is_whole(home, "a") and _is_whole(home, "b") and _nothing_aside(home)
    assert not scrubbed  # nothing was purged, so there is no text to scrub


def test_an_expiry_that_did_not_fit_is_not_taken_for_done(home: Path) -> None:
    """The marker is made first and written then: an empty one read as "already expired"."""
    _policy(home, "expire-metadata")
    real = Path.write_text

    def cut_short(self: Path, *args: Any, **kwargs: Any) -> int:
        if self.name != EXPIRED_MARKER:
            return real(self, *args, **kwargs)
        self.touch()
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    with pytest.MonkeyPatch.context() as broken:
        broken.setattr(Path, "write_text", cut_short)
        _stopped_cleanly(_apply())
    marker = home / "capsules" / "a" / EXPIRED_MARKER
    assert not marker.exists()
    assert _apply().exit_code == 0
    assert json.loads(marker.read_text())["binding_id"] == "old"


# ---------- nova serve ----------


def _dashboard_delete(home: Path) -> Any:
    dashboard = create_dashboard(
        token=TOKEN, capsule_dir=home / "capsules", db_path=home / "registry.db"
    )
    client = TestClient(dashboard, raise_server_exceptions=False)
    headers = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
    return client.delete("/api/runs/a?force=true", headers=headers)


def test_the_dashboard_refuses_while_the_audit_log_takes_no_entry(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_room(monkeypatch)
    answer = _dashboard_delete(home)
    assert answer.status_code == 507, answer.text
    assert answer.json()["detail"].startswith("storage_full: ")
    assert _is_whole(home, "a") and _nothing_aside(home)


def test_the_dashboard_names_a_full_registry_volume(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_path: Path | None) -> Any:
        raise _sqlite_full(4874)

    monkeypatch.setattr(capsule_index, "open_index", refuse)
    answer = _dashboard_delete(home)
    assert answer.status_code == 507, answer.text
    assert _is_whole(home, "a")


def test_the_dashboard_says_that_a_deleted_capsule_is_not_on_record(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(serve_audit, "append", _full)
    answer = _dashboard_delete(home)
    assert answer.status_code == 500
    assert answer.json()["detail"].startswith("audit_append_failed: the capsule was deleted")
    assert not (home / "capsules" / "a").exists()


def test_a_refusal_the_dashboard_cannot_record_is_named(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    place_hold("prod", reason="case", actor="t")
    monkeypatch.setattr(serve_audit, "append", _full)
    answer = _dashboard_delete(home)
    assert answer.status_code == 507, answer.text
    assert _is_whole(home, "a")


# ---------- the core ----------


def test_the_core_holds_the_room_until_the_capsule_is_gone(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    @contextmanager
    def room(_path: Path) -> Iterator[None]:
        seen.append("held, whole" if _is_whole(home, "a") else "held late")
        yield
        gone = _nothing_aside(home) and not (home / "capsules" / "a").exists()
        seen.append("released, gone" if gone else "released early")

    monkeypatch.setattr("novafabric.audit.audit_room", room)
    capsule_delete.execute_delete(home / "capsules", "a", None, audit_path=home / "x.jsonl")
    assert seen == ["held, whole", "released, gone"]


# ---------- a volume that is really full ----------

_IN_A_FULL_VOLUME = """
set -e
mount -t tmpfs -o size=256k none "$1"
dd if=/dev/zero of="$1/fill" bs=4k 2>/dev/null || true
shift
exec "$@"
"""


@pytest.mark.parametrize("command", ["delete", "apply"])
def test_with_a_log_on_a_really_full_volume(home: Path, tmp_path: Path, command: str) -> None:
    unshare = shutil.which("unshare")
    volume = tmp_path / "log"
    volume.mkdir()
    if unshare is None or subprocess.run(
        [unshare, "-rm", "mount", "-t", "tmpfs", "none", str(volume)],
        capture_output=True, check=False,
    ).returncode:
        pytest.skip("needs a user namespace that may mount a tmpfs")
    args = {
        "delete": ["capsule", "delete", "a", "--registry", "prod", "--age-days", "400"],
        "apply": ["retention", "apply", "-r", "prod", "--yes"],
    }[command]
    done = subprocess.run(
        [unshare, "-rm", "sh", "-c", _IN_A_FULL_VOLUME, "sh", str(volume),
         sys.executable, "-m", "novafabric.cli.main", *args],
        capture_output=True, text=True, check=False, timeout=120,
    )
    said = done.stdout + done.stderr
    assert done.returncode == 1, said
    assert "Traceback" not in said and ADVICE in said
    assert _is_whole(home, "a") and _is_whole(home, "b") and _nothing_aside(home)
