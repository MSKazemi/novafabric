"""A member capsule.yaml that is a link or cannot be read is reported, never raised.

``resolve_members`` (ADR-0122) promises that resolution never fails the whole
command: a member is ``ok``, ``missing`` or ``tampered``. The candidate check
used ``Path.is_file()``, which follows a link, and then read the digest with
``capsule_manifest_digest()``, which refuses one and raised
``NotACapsuleError`` out of ``resolve_members``. ``nova session show`` (which
calls it outside any ``try``) ended in a traceback, and ``nova session replay``
stopped before recording a per-turn refusal.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.session import (
    SessionManifest,
    add_member,
    new_session,
    replay_session,
    resolve_members,
    save_session,
    session_stats,
)

RUN_1 = "01HZ8T0A00YZ2K7N9DPBYK2W01"
RUN_2 = "01HZ8T1B00YZ2K7N9DPBYK2W02"

runner = CliRunner()


def _make_capsule(base: Path, run_id: str) -> Path:
    capsule_dir = base / run_id
    capsule_dir.mkdir(parents=True)
    manifest = {
        "schema_version": "1.0.0",
        "run_id": run_id,
        "created_at": "2026-07-15T09:00:00.000000Z",
        "finished_at": "2026-07-15T09:00:01.500000Z",
        "duration_ms": 1500,
        "status": "success",
        "usage_totals": {"total_tokens": 100},
    }
    (capsule_dir / "capsule.yaml").write_text(yaml.dump(manifest), encoding="utf-8")
    (capsule_dir / "model-calls.jsonl").write_text(
        json.dumps({"nova.cost": {"amount": 0.25, "currency": "USD"}}) + "\n", encoding="utf-8"
    )
    return capsule_dir


def _session(tmp_path: Path) -> SessionManifest:
    manifest = new_session()
    save_session(manifest, root=tmp_path)
    caps = tmp_path / "caps"
    for run_id in (RUN_1, RUN_2):
        add_member(manifest, _make_capsule(caps, run_id), root=tmp_path)
    save_session(manifest, root=tmp_path)
    return manifest


def _swap_for_link(capsule_yaml: Path, target_dir: Path) -> None:
    """Replace *capsule_yaml* with a link to a byte-identical copy elsewhere."""
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "capsule.yaml"
    shutil.copyfile(capsule_yaml, target)
    capsule_yaml.unlink()
    capsule_yaml.symlink_to(target)


def test_regular_members_still_resolve_ok(tmp_path: Path) -> None:
    manifest = _session(tmp_path)
    resolved = resolve_members(manifest, root=tmp_path)
    assert [r.status for r in resolved] == ["ok", "ok"]
    assert resolved[0].cost_by_currency == {"USD": 0.25}


def test_symlinked_capsule_yaml_is_tampered_not_raised(tmp_path: Path) -> None:
    manifest = _session(tmp_path)
    member_yaml = tmp_path / "caps" / RUN_1 / "capsule.yaml"
    # Same bytes, so the digest would match if the link were followed: the link
    # itself is what makes it not the recorded file.
    _swap_for_link(member_yaml, tmp_path / "elsewhere")

    resolved = resolve_members(manifest, root=tmp_path)

    assert [r.status for r in resolved] == ["tampered", "ok"]
    assert resolved[0].capsule_dir is not None
    # The recorded ref is relative to the session directory (``../caps/<id>``).
    assert Path(resolved[0].capsule_dir).resolve() == (tmp_path / "caps" / RUN_1).resolve()
    assert resolved[0].run_status is None
    assert resolved[0].cost_by_currency is None
    stats = session_stats(resolved)
    assert (stats.turns, stats.resolved, stats.missing, stats.tampered) == (2, 1, 0, 1)


def test_genuine_copy_in_capsule_base_still_matches(tmp_path: Path) -> None:
    manifest = _session(tmp_path)
    genuine_base = tmp_path / "moved"
    shutil.copytree(tmp_path / "caps" / RUN_1, genuine_base / RUN_1)
    _swap_for_link(tmp_path / "caps" / RUN_1 / "capsule.yaml", tmp_path / "elsewhere")

    resolved = resolve_members(manifest, root=tmp_path, capsule_base=genuine_base)

    assert resolved[0].status == "ok"
    assert resolved[0].capsule_dir == str(genuine_base / RUN_1)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root reads a mode-000 file, so there is nothing to refuse",
)
def test_unreadable_capsule_yaml_is_tampered_not_raised(tmp_path: Path) -> None:
    manifest = _session(tmp_path)
    member_yaml = tmp_path / "caps" / RUN_2 / "capsule.yaml"
    member_yaml.chmod(0)
    try:
        resolved = resolve_members(manifest, root=tmp_path)
    finally:
        member_yaml.chmod(0o644)
    assert [r.status for r in resolved] == ["ok", "tampered"]


def test_session_replay_records_a_refusal_for_a_linked_member(tmp_path: Path) -> None:
    manifest = _session(tmp_path)
    _swap_for_link(tmp_path / "caps" / RUN_1 / "capsule.yaml", tmp_path / "elsewhere")

    # The first turn is refused before any replay runs, and the default policy
    # halts there, so no member capsule is executed.
    result = replay_session(manifest.session_id, root=tmp_path, base_dir=tmp_path / "replays")

    assert result.whole_session_verdict == "refused"
    assert [t.status for t in result.turns] == ["refused"]
    assert result.turns[0].divergence is not None
    assert result.turns[0].divergence["kind"] == "precondition_refusal"


def test_session_show_reports_tampered_and_exits_zero(tmp_path: Path) -> None:
    manifest = _session(tmp_path)
    _swap_for_link(tmp_path / "caps" / RUN_1 / "capsule.yaml", tmp_path / "elsewhere")

    result = runner.invoke(
        app,
        [
            "session",
            "show",
            manifest.session_id,
            "--session-dir",
            str(tmp_path),
            "--capsule-dir",
            str(tmp_path / "no-such-base"),
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    assert result.exception is None
    # stdout only: the resolver's warning goes to stderr.
    payload = json.loads(result.stdout)
    assert [m["status"] for m in payload["members"]] == ["tampered", "ok"]
    assert payload["stats"]["tampered"] == 1
