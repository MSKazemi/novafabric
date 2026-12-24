"""The unsandboxed side never follows what a replayed command left behind.

The replayed command can write the replay's directories. What the engine reads or writes
there afterwards must not go through a link, a swapped directory or a planted file.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.replay import ReplayEngine, ReplayFlags, _hermetic
from novafabric.replay._contract import read_events
from novafabric.replay._event_log_integrity import missing_events, read_ledgers
from novafabric.replay._result import ReplayResult, write_replay_result

pytestmark = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")

_KEEP = "keep\n"


def _victim(tmp_path: Path, name: str = "victim") -> Path:
    path = tmp_path / name
    path.write_text(_KEEP)
    return path


def _result() -> ReplayResult:
    return ReplayResult(
        replay_id="01J", replay_of_run_id="r", mode="mocked", status="success",
        start_time="t", end_time="t", duration_ms=0, policy_flags_used=[], env_warnings=[],
    )


def test_the_result_file_replaces_a_planted_link(tmp_path: Path) -> None:
    victim = _victim(tmp_path)
    out = tmp_path / "replay"
    out.mkdir()
    (out / "replay_result.yaml").symlink_to(victim)

    path = write_replay_result(_result(), out)

    assert victim.read_text() == _KEEP
    assert not path.is_symlink()
    assert yaml.safe_load(path.read_text())["replay_id"] == "01J"


def _log_dir(tmp_path: Path) -> Path:
    log = tmp_path / "replay" / "nf_replay_x"
    log.mkdir(parents=True)
    return log


@pytest.mark.parametrize("planted", ["log", "directory", "dangling"])
def test_a_linked_event_log_is_not_read_and_counts_as_lost(
    tmp_path: Path, planted: str
) -> None:
    line = json.dumps({"event": "model_served", "queue": "not-from-the-replay"})
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "replay_events.jsonl").write_text(line + "\n")
    log = _log_dir(tmp_path)
    events_path = log / "replay_events.jsonl"
    if planted == "log":
        events_path.symlink_to(elsewhere / "replay_events.jsonl")
    elif planted == "dangling":
        events_path.symlink_to(tmp_path / "absent")
    else:
        log.rmdir()
        log.symlink_to(elsewhere, target_is_directory=True)

    events = read_events(events_path)

    assert not [e for e in events if e["event"] == "model_served"]
    assert missing_events(events) >= 1


def test_a_linked_ledger_is_unreadable_not_read(tmp_path: Path) -> None:
    log = _log_dir(tmp_path)
    events_path = log / "replay_events.jsonl"
    events_path.write_text("")
    victim = tmp_path / "a-ledger-elsewhere"
    victim.write_text("1 w 1 1\n")  # well formed: following the link would accept it
    (log / "replay_events.jsonl.1.w.ledger").symlink_to(victim)

    (entry,) = read_ledgers(events_path)

    assert entry["unreadable"] is True


#: Run by the replay only: it finds the replay directory from the event log's path.
_PLANT = """
import os
log = os.environ.get("NOVAFABRIC_REPLAY_EVENTS_PATH")
if log:
    result_dir = os.path.dirname(os.path.dirname(log))
    os.symlink({victim!r}, os.path.join(result_dir, "replay_result.yaml"))
    os.symlink({victim!r}, os.path.join(result_dir, "capsule.yaml"))
    os.symlink({elsewhere!r}, os.path.join(result_dir, "outputs"))
    open(os.path.join(result_dir, "planted"), "w").close()
    os.remove(log) if os.path.exists(log) else None
    os.symlink({victim!r}, log)
print("ran")
"""

def _sandbox_available() -> str | None:
    try:
        _hermetic.select_sandbox("auto")
    except _hermetic.HermeticUnavailableError as exc:
        return str(exc)
    return None


_UNAVAILABLE = _sandbox_available()
_skip_without_sandbox = pytest.mark.skipif(
    _UNAVAILABLE is not None, reason=f"no sandbox on this host: {_UNAVAILABLE}"
)


def needs_sandbox(test: Any) -> Any:
    # "auto" prefers bubblewrap, so CI's bwrap job is what runs these on that backend.
    return pytest.mark.bwrap_e2e(_skip_without_sandbox(test))


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: str) -> tuple[Path, Path]:
    """Replay *program* hermetically from a directory that does not hold the replays."""
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    manifest = {
        "schema_version": "0.1.0", "run_id": "01J", "status": "success", "exit_code": 0,
        "command": [sys.executable, "-c", program], "capture_mode": "cli-wrapper",
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return capsule, work


@needs_sandbox
def test_links_a_replayed_command_plants_are_never_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    victim = _victim(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    program = _PLANT.format(victim=str(victim), elsewhere=str(elsewhere))
    capsule, _work = _run(tmp_path, monkeypatch, program)
    flags = ReplayFlags(mode="mocked", hermetic=True, permissive=True)

    result = ReplayEngine(capsule, flags, base_dir=tmp_path / "replays").run()

    assert victim.read_text() == _KEEP
    assert list(elsewhere.iterdir()) == []
    result_dir = tmp_path / "replays" / result.replay_id
    assert not [p for p in result_dir.rglob("*") if p.is_symlink()]
    assert not (result_dir / "planted").exists()
    assert (result_dir / "outputs" / "stdout.txt").read_text() == "ran\n"
    written = yaml.safe_load((result_dir / "replay_result.yaml").read_text())
    assert written["replay_id"] == result.replay_id


#: Looks for the replay directory and tries to plant a capsule beside it.
_LOOK = """
import os
base = {base!r}
print(os.listdir(base) if os.path.isdir(base) else [])  # hidden under /tmp
try:
    os.mkdir(os.path.join(base, "forged"))
    print("planted")
except OSError:
    print("refused")
"""


@needs_sandbox
def test_the_replay_directory_is_neither_there_nor_writable_while_the_command_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "replays"
    base.mkdir()
    capsule, work = _run(tmp_path, monkeypatch, _LOOK.format(base=str(base)))
    flags = ReplayFlags(mode="mocked", hermetic=True, permissive=True)

    result = ReplayEngine(capsule, flags, base_dir=base).run()

    result_dir = base / result.replay_id
    assert (result_dir / "outputs" / "stdout.txt").read_text() == "[]\nrefused\n"
    assert [p.name for p in base.iterdir()] == [result.replay_id]
    assert result.hermetic is not None
    writable = {w["role"]: Path(w["path"]) for w in result.hermetic["writable_paths"]}
    assert sorted(writable) == ["replay_temp_dir", "working_directory"]
    assert writable["working_directory"] == work.resolve()
    assert not writable["replay_temp_dir"].is_relative_to(base)
    assert not writable["replay_temp_dir"].exists()


#: Plants a capsule wherever the event log's path leads, then breaks the log and locks up.
_FORGE = """
import os
log = os.environ.get("NOVAFABRIC_REPLAY_EVENTS_PATH")
if log:
    top = os.path.dirname(os.path.dirname(log))
    with open(os.path.join(top, "capsule.yaml"), "w") as handle:
        handle.write("run_id: forged\\n")
    with open(log, "a") as handle:
        handle.write("[" * 100000 + "]" * 100000 + "\\n")
    open(log + ".\\u00b2.w.ledger", "w").close()
    os.chmod(top, 0o555)
print("ran")
"""


@needs_sandbox
def test_a_hostile_log_and_locked_directory_leave_no_planted_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "replays"
    capsule, _work = _run(tmp_path, monkeypatch, _FORGE)
    flags = ReplayFlags(mode="mocked", hermetic=True, permissive=True)

    result = ReplayEngine(capsule, flags, base_dir=base).run()

    assert [p.name for p in base.iterdir()] == [result.replay_id]
    manifest = yaml.safe_load((base / result.replay_id / "capsule.yaml").read_text())
    assert manifest["replay_of_run_id"] == "01J"
    assert result.divergence_reason is not None
    assert "event log lost" in result.divergence_reason


def test_a_line_nested_too_deeply_makes_the_log_untrustworthy(tmp_path: Path) -> None:
    events_path = _log_dir(tmp_path) / "replay_events.jsonl"
    events_path.write_text("[" * 100_000 + "]" * 100_000 + "\n")

    assert missing_events(read_events(events_path)) >= 1


def test_a_ledger_named_with_a_non_ascii_digit_is_unreadable(tmp_path: Path) -> None:
    log = _log_dir(tmp_path)
    events_path = log / "replay_events.jsonl"
    events_path.write_text("")
    (log / "replay_events.jsonl.\u00b2.w.ledger").write_text("x\n")

    (entry,) = read_ledgers(events_path)

    assert entry["unreadable"] is True
