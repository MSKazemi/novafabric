"""``ops.backup.failed`` keeps the local backup path on this host (issue #276).

The backup alert sent the absolute path of the backup set in ``payload.target``,
in the subject (``backup:/home/<user>/…``) and, through the exception message, in
``payload.reason`` to every outbound sink. ``capsule_dir`` is stripped for
exactly that reason. The full path now travels only in ``target_path``, a
local-only key; the outbound record names the target's final component.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from novafabric.events import sources
from novafabric.events.hygiene import LOCAL_ONLY_PAYLOAD_KEYS, strip_local_only


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def _fake(**kwargs: Any) -> None:
        calls.append(kwargs)

    monkeypatch.setattr("novafabric.events.alerts.emit_ops_alert", _fake)
    return calls


def _outbound(call: dict[str, Any]) -> dict[str, Any]:
    record = {"subject": {"ref": call["subject_ref"]}, "payload": call["payload"]}
    return strip_local_only(record)


def test_target_path_is_a_local_only_key() -> None:
    assert "target_path" in LOCAL_ONLY_PAYLOAD_KEYS
    assert "capsule_dir" in LOCAL_ONLY_PAYLOAD_KEYS


def test_full_path_is_kept_locally_and_stripped_outbound(
    captured: list[dict[str, Any]],
) -> None:
    target = "/srv/operator-x/backups/set-2026-12-11"
    sources.emit_backup_failed_alert(
        operation="verify", target=target, reason=f"cannot read {target}/manifest.json"
    )

    (call,) = captured
    assert call["payload"]["target_path"] == target  # local events.jsonl keeps it
    assert call["payload"]["target"] == "set-2026-12-11"
    assert call["subject_ref"] == "backup:set-2026-12-11"
    assert call["payload"]["reason"] == "cannot read set-2026-12-11/manifest.json"

    outbound = _outbound(call)
    assert "target_path" not in outbound["payload"]
    assert "/srv/operator-x" not in repr(outbound)


def test_home_directory_is_shortened_in_the_reason(
    captured: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "home" / "someone"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    sources.emit_backup_failed_alert(
        operation="create",
        target="/mnt/out/set-1",
        reason=f"signing key {home}/.config/nova/key.pem is unreadable",
    )

    (call,) = captured
    assert call["payload"]["reason"] == "signing key ~/.config/nova/key.pem is unreadable"
    assert str(home) not in repr(_outbound(call))


def test_reason_without_paths_is_unchanged(captured: list[dict[str, Any]]) -> None:
    sources.emit_backup_failed_alert(
        operation="verify", target="/backups/set-1", reason="3 mismatched, 0 missing"
    )
    (call,) = captured
    assert call["payload"]["reason"] == "3 mismatched, 0 missing"


@pytest.mark.parametrize(
    ("target", "name"),
    [("/backups/set-1/", "set-1"), ("relative-set", "relative-set"), ("/", "backup"), ("", "backup")],
)
def test_target_name_edge_cases(
    captured: list[dict[str, Any]], target: str, name: str
) -> None:
    sources.emit_backup_failed_alert(operation="verify", target=target, reason="r")
    (call,) = captured
    assert call["payload"]["target"] == name
    assert call["subject_ref"] == f"backup:{name}"
    assert call["payload"]["target_path"] == target
