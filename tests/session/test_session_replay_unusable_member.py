"""A member whose recorded files the replay engine refuses is a refused turn.

A session member's integrity check (``capsule_ref``) covers its
``capsule.yaml`` only. Its ``tool-calls.jsonl``, ``model-calls.jsonl``,
``env.lock`` and ``replay.yaml`` can still be a link, a FIFO, a directory,
unreadable or unparseable; the per-capsule engine refuses to read such a file
(``CapsuleRequiredFileError`` / ``yaml.YAMLError``) before it runs anything.

Before the fix ``replay_session`` let that refusal escape: the CLI stopped with
exit 2 and the turns already replayed never reached a ``SessionReplayResult``.
``plan_session_replay`` promised that an unreadable tool log never fails the
plan, but it did. Under test:

- the refusing member is a ``refused`` turn (``precondition_refusal``) naming
  the file, after the turns already replayed;
- it halts the session by default and is passed with ``continue_past_refusal``;
- an unparseable ``replay.yaml`` is refused the same way;
- the dry-run plan leaves that turn's tool exposure ``None`` and does not raise;
- the CLI writes the result and exits 1 (verdict ``refused``), never 2.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.session import (
    add_member,
    new_session,
    plan_session_replay,
    replay_session,
    save_session,
)
from novafabric.session.replay import SESSION_REPLAY_RESULT_FILENAME

RUN_1 = "01HZ8T0A00YZ2K7N9DPBYK2W01"
RUN_2 = "01HZ8T1B00YZ2K7N9DPBYK2W02"
PASS_CMD = [sys.executable, "-c", "pass"]

needs_symlinks = pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")


def _make_capsule(base: Path, run_id: str) -> Path:
    capsule_dir = base / run_id
    capsule_dir.mkdir(parents=True)
    (capsule_dir / "capsule.yaml").write_text(
        yaml.dump(
            {
                "schema_version": "1.0.0",
                "run_id": run_id,
                "created_at": "2026-07-15T09:00:00.000000Z",
                "status": "success",
                "command": PASS_CMD,
            }
        )
    )
    (capsule_dir / "model-calls.jsonl").write_text("")
    return capsule_dir


def _build(tmp_path: Path) -> tuple[str, Path, Path, Path]:
    root, caps, replays = tmp_path / "sessions", tmp_path / "caps", tmp_path / "replays"
    manifest = new_session(kind="conversation")
    save_session(manifest, root=root)
    for run_id in (RUN_1, RUN_2):
        add_member(manifest, _make_capsule(caps, run_id), root=root)
    save_session(manifest, root=root)
    return manifest.session_id, root, caps, replays


def _link_tool_log(capsule_dir: Path, tmp_path: Path) -> None:
    """Make the member's tool log a symbolic link (the digest does not see it)."""
    outside = tmp_path / "outside.jsonl"
    outside.write_text('{"tool_call_id": "t1", "tool_name": "x"}\n')
    os.symlink(outside, capsule_dir / "tool-calls.jsonl")


@needs_symlinks
def test_linked_tool_log_is_a_refused_turn_after_the_replayed_ones(tmp_path: Path) -> None:
    sid, root, caps, replays = _build(tmp_path)
    _link_tool_log(caps / RUN_2, tmp_path)

    result = replay_session(sid, root=root, capsule_base=caps, base_dir=replays)

    assert [t.status for t in result.turns] == ["reproduced", "refused"]
    refused = result.turns[1]
    assert refused.source_capsule_id == RUN_2
    assert refused.replay_capsule_id is None
    assert refused.divergence is not None
    assert refused.divergence["kind"] == "precondition_refusal"
    assert "tool-calls.jsonl" in refused.divergence["detail"]
    assert result.whole_session_verdict == "refused"


def test_refusal_halts_by_default_and_continue_passes_it(tmp_path: Path) -> None:
    sid, root, caps, replays = _build(tmp_path)
    # A directory where a stream file belongs: present, but not a regular file.
    (caps / RUN_1 / "tool-calls.jsonl").mkdir()

    halted = replay_session(sid, root=root, capsule_base=caps, base_dir=replays)
    assert [t.status for t in halted.turns] == ["refused"]
    assert halted.whole_session_verdict == "refused"

    passed = replay_session(
        sid, root=root, capsule_base=caps, base_dir=replays, continue_past_refusal=True
    )
    assert [t.status for t in passed.turns] == ["refused", "reproduced"]
    assert passed.continue_past_refusal is True
    assert passed.whole_session_verdict == "refused"
    assert passed.to_json_dict()["continue_past_refusal"] is True


def test_unparseable_replay_policy_is_a_refused_turn(tmp_path: Path) -> None:
    sid, root, caps, replays = _build(tmp_path)
    (caps / RUN_1 / "replay.yaml").write_text("tool_overrides: [unclosed\n")

    result = replay_session(sid, root=root, capsule_base=caps, base_dir=replays)

    assert [t.status for t in result.turns] == ["refused"]
    assert result.turns[0].divergence is not None
    assert result.turns[0].divergence["detail"].startswith("member capsule cannot be replayed")


@needs_symlinks
def test_dry_run_plan_does_not_fail_on_a_linked_tool_log(tmp_path: Path) -> None:
    sid, root, caps, replays = _build(tmp_path)
    _link_tool_log(caps / RUN_1, tmp_path)

    plan = plan_session_replay(sid, root=root, capsule_base=caps)

    assert [t.integrity for t in plan.turns] == ["ok", "ok"]
    assert plan.turns[0].tool_exposure is None
    assert plan.turns[1].tool_exposure is not None
    assert not replays.exists()


@needs_symlinks
def test_cli_writes_the_result_and_exits_1_not_2(tmp_path: Path) -> None:
    sid, root, caps, replays = _build(tmp_path)
    _link_tool_log(caps / RUN_2, tmp_path)

    result = CliRunner().invoke(
        app,
        [
            "session",
            "replay",
            sid,
            "--session-dir",
            str(root),
            "--capsule-dir",
            str(caps),
            "--output-dir",
            str(replays),
        ],
    )

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    written = list(replays.glob(f"session-replay-*/{SESSION_REPLAY_RESULT_FILENAME}"))
    assert len(written) == 1
