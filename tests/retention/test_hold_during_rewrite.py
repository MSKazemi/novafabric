"""A legal hold placed while a capsule is rewritten or a key is deleted is never ignored.

``nova redact``, the redact route of ``nova serve``, ``nova migrate-schema`` and tenant
key revocation read the holds and then acted, and hold placement shared no lock with
them: ``hold create`` reported success and the change was made right after.

Pinned here, with the lock that deletes use
(:mod:`retention.test_hold_during_delete`):

* a hold placed after the first check and before the write is honoured;
* a placement made while the write runs returns only after it, and says so;
* when the lock cannot be taken, nothing is changed.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.capsule import _recorded_manifest
from novafabric.capsule._manifest_write import ManifestWriteError
from novafabric.capture import recover
from novafabric.cli import migrate_schema, redact
from novafabric.cli.main import app
from novafabric.pii.dek import DEKStore, ErasureHeldReceipt, ErasureReceipt, row_copies
from novafabric.retention.holds import (
    WAITED_FOR_DELETE,
    active_hold_ids,
    canonical_holds_root,
    place_hold,
)
from novafabric.server import capsule_delete
from novafabric.trust import tenant_keys
from retention.test_hold_during_delete import _Placement

pytest.importorskip("fcntl")

runner = CliRunner()
RUN = "run-1"
SECRET = "AKIA" + "ABCDEFGHIJKLMNOP"
TOKEN = "test-token-1234567890abcdef"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "nf"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    return h


def _capsule(home: Path) -> Path:
    cap = home / "capsules" / RUN
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(f"run_id: {RUN}\n")
    (cap / "manifest.json").write_text(json.dumps({"run_id": RUN}))
    (cap / "trace.jsonl").write_text(json.dumps({"k": SECRET}) + "\n")
    (cap / "redaction-proof.json").write_text(
        json.dumps(
            {
                "findings": [{"finding_id": "f1", "rule_id": "r"}],
                "unsafe_skips": [
                    {
                        "finding_id": "f1",
                        "rule_id": "r",
                        "rationale": "false positive",
                        "decided_by": "cli",
                        "decided_at": "2026-01-01T00:00:00Z",
                    }
                ],
            }
        )
    )
    return cap


def _snapshot(directory: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(directory)): p.read_bytes()
        for p in directory.rglob("*")
        if p.is_file()
    }


def _place_during(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> _Placement:
    """Place a hold just before ``owner.name`` runs, which is where the change is made."""
    placement = _Placement()
    real = getattr(owner, name)

    def write(*args: Any, **kwargs: Any) -> Any:
        placement.start()
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, write)
    return placement


def _place_after(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> None:
    """Place a hold when the check ``owner.name`` has passed, before anything else."""
    real = getattr(owner, name)

    def check(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        place_hold("prod", "litigation", actor="legal")
        return result

    monkeypatch.setattr(owner, name, check)


def _serve_redact(tmp_path: Path, cap: Path) -> Any:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    served = create_app(
        token=TOKEN, capsule_dir=cap.parent, db_path=tmp_path / "registry.db", static_dir=None
    )
    headers = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
    with TestClient(served) as client:
        return client.post(f"/api/runs/{RUN}/redact", headers=headers, json={"confirmed": True})


def _migrate(cap: Path) -> Any:
    return runner.invoke(
        app, ["migrate-schema", "--capsule-dir", str(cap.parent)], env={"COLUMNS": "400"}
    )


def _assert_waited(placement: _Placement) -> None:
    placement.finish()
    assert not placement.returned_early, "the hold was accepted and the change still made"
    assert WAITED_FOR_DELETE in placement.warnings
    assert active_hold_ids()


# --- a placement made while the change is written -------------------------------


def test_a_rescan_makes_a_placement_wait(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.capture._redaction_limit import StagedRedaction

    cap = _capsule(home)
    placement = _place_during(monkeypatch, StagedRedaction, "commit")

    result = runner.invoke(app, ["redact", str(cap)])

    assert result.exit_code == 0, result.output
    assert SECRET not in (cap / "trace.jsonl").read_text()
    _assert_waited(placement)


def test_a_proof_edit_makes_a_placement_wait(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(home)
    placement = _place_during(monkeypatch, redact, "_write_proof")

    result = runner.invoke(app, ["redact", str(cap), "--clear-unsafe-skips"])

    assert result.exit_code == 0, result.output
    _assert_waited(placement)


def test_the_redact_route_makes_a_placement_wait(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture._redaction_limit import StagedRedaction

    cap = _capsule(home)
    placement = _place_during(monkeypatch, StagedRedaction, "commit")

    response = _serve_redact(tmp_path, cap)

    assert response.status_code == 200, response.text
    _assert_waited(placement)


def test_a_migration_makes_a_placement_wait(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(home)
    placement = _place_during(monkeypatch, migrate_schema, "atomic_write_bytes")

    result = _migrate(cap)

    assert result.exit_code == 0, result.output
    assert "schema_version" in (cap / "manifest.json").read_text()
    _assert_waited(placement)


def test_a_revocation_makes_a_placement_wait(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keks = tmp_path / "keks"
    keks.mkdir()
    (keks / "acme.kek").write_bytes(b"k" * 32)
    placement = _place_during(monkeypatch, tenant_keys, "_record_revocation")

    assert tenant_keys.revoke_tenant_kek(keks, "acme") is True

    _assert_waited(placement)


# --- a hold placed after the first check ----------------------------------------


def test_a_proof_edit_refuses_a_hold_placed_after_its_check(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(home)
    before = _snapshot(cap)
    _place_after(monkeypatch, redact, "_refuse_when_held")

    result = runner.invoke(app, ["redact", str(cap), "--clear-unsafe-skips"])

    assert result.exit_code == 2, result.output
    assert "legal hold" in result.output
    assert _snapshot(cap) == before


def test_a_migration_refuses_a_hold_placed_after_its_check(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(home)
    before = _snapshot(cap)
    _place_after(monkeypatch, migrate_schema, "_kept_as_it_is")

    result = _migrate(cap)

    assert result.exit_code == 1, result.output
    assert "legal hold" in " ".join(result.output.split())
    assert _snapshot(cap) == before


# --- the lock cannot be taken ---------------------------------------------------


def _break_the_lock() -> None:
    """A directory under the lock's name: it cannot be opened for writing."""
    (canonical_holds_root() / ".delete.lock").mkdir(parents=True)


@pytest.mark.parametrize(
    ("args", "code"),
    [([], 2), (["--clear-unsafe-skips"], 2)],
    ids=["rescan", "proof-edit"],
)
def test_nothing_is_redacted_when_the_lock_cannot_be_taken(
    home: Path, args: list[str], code: int
) -> None:
    cap = _capsule(home)
    _break_the_lock()
    before = _snapshot(cap)

    result = runner.invoke(app, ["redact", str(cap), *args], env={"COLUMNS": "400"})

    assert result.exit_code == code, result.output
    assert "Nothing was changed" in " ".join(result.output.split())
    assert _snapshot(cap) == before


def test_the_redact_route_writes_nothing_when_the_lock_cannot_be_taken(
    home: Path, tmp_path: Path
) -> None:
    cap = _capsule(home)
    _break_the_lock()
    before = _snapshot(cap)

    response = _serve_redact(tmp_path, cap)

    assert response.status_code == 409, response.text
    assert "Nothing was changed" in response.json()["detail"]
    assert str(tmp_path) not in response.text
    assert _snapshot(cap) == before


def test_nothing_is_migrated_when_the_lock_cannot_be_taken(home: Path) -> None:
    cap = _capsule(home)
    _break_the_lock()
    before = _snapshot(cap)

    result = _migrate(cap)

    assert result.exit_code == 1, result.output
    assert _snapshot(cap) == before


def _revoke(keks: Path) -> None:
    tenant_keys.revoke_tenant_kek(keks, "acme")


@pytest.mark.parametrize("revoke", [_revoke], ids=["key"])
def test_the_key_stays_when_the_lock_cannot_be_taken(
    home: Path, tmp_path: Path, revoke: Callable[[Path], None]
) -> None:
    keks = tmp_path / "keks"
    keks.mkdir()
    (keks / "acme.kek").write_bytes(b"k" * 32)
    _break_the_lock()

    with pytest.raises(OSError):
        revoke(keks)

    assert (keks / "acme.kek").is_file()
    assert not (keks / tenant_keys.REVOKED_TENANTS_FILE).exists()


# -- crypto-shred -----------------------------------------------------------

SUBJECT = "user-42"


def _subject_key(home: Path) -> None:
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek(SUBJECT)
    store.close()


def _key_is_there(home: Path) -> bool:
    store = DEKStore(home / "dek.db")
    try:
        return store.get_dek(SUBJECT) is not None
    finally:
        store.close()


def _erase(home: Path, **kwargs: Any) -> Any:
    store = DEKStore(home / "dek.db")
    try:
        return store.erase_subject(SUBJECT, [RUN], retention_months=0, **kwargs)
    finally:
        store.close()


def test_a_placement_waits_while_a_subject_key_is_destroyed(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.mkdir(parents=True)
    _subject_key(home)
    # Runs after the last read of the holds and before the commit that deletes the key.
    placement = _place_during(monkeypatch, row_copies, "find_row_copies")

    receipt = _erase(home)

    _assert_waited(placement)
    assert isinstance(receipt, ErasureReceipt)
    assert not _key_is_there(home)
    assert WAITED_FOR_DELETE in placement.warnings


def test_a_hold_placed_before_the_last_read_keeps_the_subject_key(home: Path) -> None:
    home.mkdir(parents=True)
    _subject_key(home)

    receipt = _erase(
        home,
        before_destroy=lambda _: place_hold("prod", "litigation", actor="legal") and None,
    )

    assert isinstance(receipt, ErasureHeldReceipt)
    assert _key_is_there(home)


def test_the_subject_key_stays_when_the_lock_cannot_be_taken(home: Path) -> None:
    home.mkdir(parents=True)
    _subject_key(home)
    _break_the_lock()

    with pytest.raises(OSError):
        _erase(home)

    assert _key_is_there(home)


def test_pii_erase_keeps_the_key_and_says_why_when_the_lock_cannot_be_taken(home: Path) -> None:
    home.mkdir(parents=True)
    _subject_key(home)
    _break_the_lock()

    result = runner.invoke(
        app, ["pii", "erase", SUBJECT, "--retention-months", "0"], env={"COLUMNS": "400"}
    )

    assert result.exit_code == 1, result.output
    assert "Erasure failed" in result.output
    assert ".delete.lock" in result.output
    assert _key_is_there(home)


# -- capsule.yaml writers and recovery --------------------------------------

KILLED = "01KILLEDRUN00000000000000"


def _killed_capture(home: Path) -> Path:
    """What a killed capture leaves: raw streams and a free run lock."""
    cap = home / "capsules" / KILLED
    cap.mkdir(parents=True, mode=0o700)
    (cap / "trace.jsonl").write_text(json.dumps({"k": SECRET}) + "\n")
    (cap.parent / f".{KILLED}.capture.lock").touch(mode=0o600)
    return cap


def _rewrite_manifest(cap: Path) -> None:
    _recorded_manifest.write_recorded_manifest(
        cap, f"run_id: {RUN}\nnote: added\n", command="nova test", actor="tester"
    )


def test_a_placement_waits_while_a_capsule_manifest_is_replaced(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(home)
    placement = _place_during(monkeypatch, _recorded_manifest, "write_capsule_manifest")

    _rewrite_manifest(cap)

    _assert_waited(placement)
    assert "note: added" in (cap / "capsule.yaml").read_text()


def test_a_hold_placed_after_the_first_check_keeps_the_manifest(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(home)
    before = (cap / "capsule.yaml").read_bytes()
    _place_after(monkeypatch, capsule_delete, "check_rewritable")

    with pytest.raises(ManifestWriteError, match="legal hold"):
        _rewrite_manifest(cap)

    assert (cap / "capsule.yaml").read_bytes() == before


def test_the_manifest_stays_when_the_lock_cannot_be_taken(home: Path) -> None:
    cap = _capsule(home)
    _break_the_lock()
    before = _snapshot(cap)

    with pytest.raises(ManifestWriteError, match="cannot be locked"):
        _rewrite_manifest(cap)

    assert _snapshot(cap) == before


def test_a_placement_waits_while_a_killed_capture_is_recovered(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _killed_capture(home)
    placement = _Placement()
    real = recover.atomic_write_bytes

    def write(*args: Any, **kwargs: Any) -> Any:
        if not placement.done.is_set() and not placement.returned_early:
            monkeypatch.setattr(recover, "atomic_write_bytes", real)  # once only
            placement.start()
        return real(*args, **kwargs)

    monkeypatch.setattr(recover, "atomic_write_bytes", write)

    [outcome] = recover.recover_capsules(home / "capsules")

    _assert_waited(placement)
    assert outcome.status == "recovered", outcome.detail


def test_a_killed_capture_is_left_when_the_lock_cannot_be_taken(home: Path) -> None:
    cap = _killed_capture(home)
    _break_the_lock()
    before = _snapshot(cap)

    [outcome] = recover.recover_capsules(home / "capsules")

    assert outcome.status == "held", outcome.detail
    assert _snapshot(cap) == before
