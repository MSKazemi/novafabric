"""``nova doctor --recover`` leaves a held capsule as it is, and records what it changes."""

from __future__ import annotations

import json
import stat
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.audit import AuditLog, resolve_audit_log_path
from novafabric.capture import _run_lock, recover
from novafabric.cli.main import app

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes and flock")

RUN = "01KILLEDRUN00000000000000"
SECRET = "sk-p" + "roj-Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh"


@pytest.fixture
def killed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """What a killed capture leaves in the default store: raw streams and a free lock."""
    home = tmp_path / "nf"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    return _killed(home / "capsules", RUN)


def _killed(store: Path, name: str) -> Path:
    capsule = store / name
    capsule.mkdir(parents=True, mode=0o700)
    (capsule / "trace.jsonl").write_text(json.dumps({"key": SECRET}) + "\n")
    (store / f".{name}.capture.lock").touch(mode=0o600)
    return capsule


def _registry(capsule: Path) -> Path:
    registry = capsule.parents[1] / "registries" / "other"
    registry.mkdir(parents=True, exist_ok=True)
    return registry


def _hold(capsule: Path) -> None:
    from novafabric.retention.holds import place_hold

    place_hold("other", "case 1", actor="t")


def _damaged_ledger(capsule: Path) -> None:
    (_registry(capsule) / "holds.jsonl").write_text("{broken\n")


def _worm(capsule: Path, run_id: str) -> None:
    from novafabric.storage._local_worm import LocalWormAdapter

    LocalWormAdapter(_registry(capsule) / "worm.db").put(run_id, b"x", retention_days=30)


def _worm_lock(capsule: Path) -> None:
    _worm(capsule, RUN)


def _damaged_worm(capsule: Path) -> None:
    (_registry(capsule) / "worm.db").write_bytes(b"not a database, whatever its name says")


def _tree(store: Path) -> dict[str, bytes]:
    return {str(p.relative_to(store)): p.read_bytes() for p in store.rglob("*") if p.is_file()}


def _entries() -> list[tuple[str, str, dict[str, object]]]:
    log = resolve_audit_log_path()
    if not log.exists():
        return []
    return [
        (e.resource_id, e.actor, e.details)
        for e in AuditLog(log).query()
        if e.event_type.value == "capsule.rewrite"
    ]


@pytest.mark.parametrize("masked", [False, True])
@pytest.mark.parametrize(
    ("limit", "said"),
    [
        pytest.param(_hold, "legal hold", id="hold"),
        pytest.param(_damaged_ledger, "legal hold", id="damaged-ledger"),
        pytest.param(_worm_lock, "WORM lock", id="worm-lock"),
        pytest.param(_damaged_worm, "cannot be read", id="damaged-worm"),
    ],
)
def test_a_held_capsule_is_left_as_it_is(
    killed: Path, limit: Callable[[Path], None], said: str, masked: bool
) -> None:
    if masked:
        _run_lock.mark_masked(killed.parent, RUN)
    limit(killed)
    before = _tree(killed.parent)

    result = CliRunner().invoke(app, ["doctor", "--recover"])

    assert result.exit_code == 1, result.output
    assert f"held {RUN}" in result.output
    assert said in result.output
    assert "raw files were kept" in result.output
    assert _tree(killed.parent) == before
    assert stat.S_IMODE(killed.stat().st_mode) == 0o700
    assert _entries() == []


def test_it_is_recovered_once_the_hold_is_released(killed: Path) -> None:
    from novafabric.retention.holds import place_hold, release_hold

    hold = place_hold("other", "case 1", actor="t")
    assert [o.status for o in recover.recover_capsules(killed.parent)] == ["held"]
    release_hold(hold.hold_id, actor="t")
    assert [o.status for o in recover.recover_capsules(killed.parent)] == ["recovered"]
    assert SECRET not in (killed / "trace.jsonl").read_text()


def test_a_lock_on_another_run_does_not_hold_it(killed: Path) -> None:
    """It has no manifest to name its run; the directory name is the run id."""
    _worm(killed, "01ANOTHERRUN000000000000")
    assert [o.status for o in recover.recover_capsules(killed.parent)] == ["recovered"]


def test_a_hold_beside_another_store_named_on_the_command_line_counts(
    killed: Path, tmp_path: Path
) -> None:
    other = _killed(tmp_path / "elsewhere" / "capsules", RUN)
    (tmp_path / "elsewhere" / "registries" / "r").mkdir(parents=True)
    (tmp_path / "elsewhere" / "registries" / "r" / "holds.jsonl").write_text("{broken\n")
    assert [o.status for o in recover.recover_capsules(other.parent)] == ["held"]


def test_a_recovery_leaves_one_audit_entry(killed: Path) -> None:
    result = CliRunner().invoke(app, ["doctor", "--recover"])
    assert result.exit_code == 0, result.output
    ((run, actor, details),) = _entries()
    assert (run, actor) == (RUN, "cli-user")
    assert details == {
        "command": "nova doctor --recover",
        "capsule_dir": str(killed.parent),
        "completed": True,
        "files_withheld": False,
    }
    assert SECRET not in resolve_audit_log_path().read_text()


def test_the_entry_says_that_files_were_withheld(killed: Path) -> None:
    _run_lock.mark_masked(killed.parent, RUN)
    assert [o.status for o in recover.recover_capsules(killed.parent)] == ["recovered"]
    ((_, _, details),) = _entries()
    assert details["files_withheld"] is True


def test_a_run_with_nothing_to_redact_leaves_no_entry(killed: Path) -> None:
    recover.recover_capsules(killed.parent)
    assert [o.status for o in recover.recover_capsules(killed.parent)] in ([], ["already"])
    assert len(_entries()) == 1


def test_a_failed_redaction_is_recorded_as_not_completed(
    killed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture.secrets import SecretScannerV0

    def boom(self: object) -> None:
        raise RuntimeError("scanner failed")

    monkeypatch.setattr(SecretScannerV0, "scan_and_redact", boom)
    (outcome,) = recover.recover_capsules(killed.parent)
    assert outcome.status == "failed" and "scanner failed" in outcome.detail
    ((_, _, details),) = _entries()
    assert details["completed"] is False


def test_with_no_room_in_the_audit_log_nothing_is_changed(
    killed: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    blocked = tmp_path / "a-file"
    blocked.write_text("")
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(blocked / "audit.jsonl"))
    before = _tree(killed.parent)
    result = CliRunner().invoke(app, ["doctor", "--recover"])
    assert result.exit_code == 1, result.output
    assert "recover failed" in result.output and "raw files were kept" in result.output
    assert _tree(killed.parent) == before


def test_an_entry_that_fails_after_the_change_is_printed(
    killed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(self: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(AuditLog, "append", full)
    result = CliRunner().invoke(app, ["doctor", "--recover"])
    assert result.exit_code == 1, result.output
    assert f"recovered {RUN}, but not recorded" in result.output
    assert '"event_type": "capsule.rewrite"' in result.output
    assert SECRET not in (killed / "trace.jsonl").read_text()


def test_the_capture_redacts_its_own_streams_whatever_is_held(killed: Path) -> None:
    """A capture that fails to finish still redacts: its raw files were never kept evidence."""
    _hold(killed)
    outcome = recover.redact_after_failed_finalise(RUN, killed)
    assert outcome.status == "recovered"
    assert SECRET not in (killed / "trace.jsonl").read_text()
