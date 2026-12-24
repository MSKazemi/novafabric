"""Each ratchet rotation erases a signing key, so it leaves an audit entry first."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.audit import AuditLog, resolve_audit_log_path
from novafabric.cli.main import app
from novafabric.trust.novaseal import ratchet
from novafabric.trust.novaseal.ratchet import (
    EpochRegistry,
    RatchetError,
    init_ratchet,
    load_state,
    rotate,
)


@pytest.fixture
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "ratchet"
    monkeypatch.setenv("NOVAFABRIC_RATCHET_DIR", str(directory))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    init_ratchet("node-a", directory)
    return directory


def _entries() -> list[tuple[str, str, str, dict[str, object]]]:
    return [
        (e.event_type.value, e.actor, e.resource_id, e.details)
        for e in AuditLog(resolve_audit_log_path()).query()
    ]


def test_the_entry_names_the_node_the_epochs_and_the_new_key(state_dir: Path) -> None:
    old = load_state("node-a", state_dir)
    new = rotate("node-a", state_dir)
    pem = EpochRegistry(state_dir).records("node-a")[-1].public_key_pem
    assert _entries() == [
        (
            "seal.ratchet.rotate",
            "python-api",
            "node-a",
            {
                "ratchet_dir": str(state_dir),
                "replaced_epoch": 0,
                "epoch": 1,
                "public_key_sha256": hashlib.sha256(pem.encode()).hexdigest(),
            },
        )
    ]
    log = resolve_audit_log_path().read_text()
    assert old.chain_key_hex not in log and new.chain_key_hex not in log
    assert AuditLog(resolve_audit_log_path()).verify() == []


def test_the_command_records_who_ran_it(state_dir: Path) -> None:
    result = CliRunner().invoke(app, ["seal", "ratchet", "rotate", "--node-id", "node-a"])
    assert result.exit_code == 0, result.output
    assert [entry[1] for entry in _entries()] == ["cli-user"]


def test_the_dashboard_route_records_its_caller(state_dir: Path, tmp_path: Path) -> None:
    from novafabric.serve.app import create_app

    token = "t" * 40
    (tmp_path / "caps").mkdir()
    client = TestClient(
        create_app(token=token, capsule_dir=tmp_path / "caps", db_path=None, static_dir=None)
    )
    response = client.post(
        "/api/seal/ratchet/rotate",
        headers={"host": "127.0.0.1:4321", "authorization": f"Bearer {token}"},
        json={"node_id": "node-a", "confirmed": True},
    )
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True, response.text
    ((_, actor, _, _),) = _entries()
    assert actor.startswith("serve:") and token not in actor


def test_nothing_is_rotated_when_the_log_cannot_take_the_entry(
    state_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a-file").write_text("")
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "a-file" / "audit.jsonl"))
    before = {p.name: p.read_bytes() for p in state_dir.iterdir()}
    with pytest.raises(RatchetError, match="was not rotated") as caught:
        rotate("node-a", state_dir)
    assert str(tmp_path) not in str(caught.value)  # `nova serve` returns this message
    result = CliRunner().invoke(app, ["seal", "ratchet", "rotate", "--node-id", "node-a"])
    assert result.exit_code == 1
    assert "was not rotated" in " ".join(result.output.split())
    assert {p.name: p.read_bytes() for p in state_dir.iterdir()} == before


def test_a_rotation_that_fails_after_its_entry_is_repeated_with_the_same_key(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(ratchet, "_write_state", full)
        with pytest.raises(OSError, match="No space"):
            rotate("node-a", state_dir)
    assert load_state("node-a", state_dir).epoch == 0
    assert rotate("node-a", state_dir).epoch == 1
    first, second = (json.dumps(entry[3], sort_keys=True) for entry in _entries())
    assert first == second


def test_a_node_without_a_state_leaves_no_entry(state_dir: Path) -> None:
    with pytest.raises(RatchetError, match="no ratchet state"):
        rotate("node-b", state_dir)
    assert _entries() == []
