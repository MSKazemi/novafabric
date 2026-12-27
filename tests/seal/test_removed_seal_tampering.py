"""A seal removed without a record reads as tampering when the log holds the run.

The log keeps each seal's ``run_id`` and sorted evidence digests (slices 1-2). A capsule
whose ``.seal/`` is gone, with no unseal record that explains the removal, but whose
``run_id`` the log holds, was sealed and is no longer: ``nova verify`` must exit 1 and
say tampering, not "never sealed".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.capsule._unseal import UnsealEvent, UnsealRecord
from novafabric.cli.main import app
from novafabric.trust.novaseal import KeyConfig, NovaSeal, removed_seal
from novafabric.trust.novaseal.merkle import MerkleLog

from ._x509_pki import make_pki

runner = CliRunner()
RUN = "run-2026-0735"
OTHER = "run-2026-0736"
KEPT = ".seal.unsealed-20260101T000000Z"


def _digest(n: int) -> str:
    return f"sha256:{n:064x}"


EVIDENCE = {"events.jsonl": {"sha256": _digest(1), "size_bytes": 3}}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An isolated NOVAFABRIC_HOME, so no real seal config or log is read."""
    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(root))
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(root / "log.db"))
    return root


def _seal_into_log(home: Path, run_id: str) -> None:
    """Seal a manifest for *run_id* into the log at ``home/log.db``."""
    pki = make_pki("removed-seal")
    (home / "k.pem").write_bytes(pki.leaf.key_pem)
    (home / "c.pem").write_bytes(pki.leaf.cert_pem)
    config = KeyConfig(profile="local", key_path=str(home / "k.pem"), cert_path=str(home / "c.pem"))
    manifest = {"run_id": run_id, "evidence_digests": EVIDENCE}
    with NovaSeal(config=config, tsa_url="", db_path=str(home / "log.db")) as seal:
        seal.seal(manifest)


def _capsule(home: Path, run_id: str) -> Path:
    capsule = home / "cap"
    capsule.mkdir()
    (capsule / "events.jsonl").write_text("one\n")
    (capsule / "capsule.yaml").write_text(
        json.dumps({"run_id": run_id, "evidence_digests": EVIDENCE})
    )
    return capsule


def _verify(capsule: Path) -> tuple[int, str]:
    result = runner.invoke(app, ["verify", str(capsule)])
    return result.exit_code, " ".join(result.output.split())


def test_a_removed_seal_of_a_logged_run_is_tampering(home: Path) -> None:
    _seal_into_log(home, RUN)
    capsule = _capsule(home, RUN)  # .seal/ was removed; no unseal record

    code, output = _verify(capsule)

    assert code == 1
    assert "TAMPERED" in output and RUN in output
    assert "not an unseal" in output


def test_a_run_the_log_does_not_hold_is_not_tampering(home: Path) -> None:
    _seal_into_log(home, OTHER)
    capsule = _capsule(home, RUN)

    code, output = _verify(capsule)

    assert code == 1
    assert "TAMPERED" not in output
    assert "not sealed" in output or "No .seal" in output


def test_with_no_log_the_old_message_stands(home: Path) -> None:
    capsule = _capsule(home, RUN)  # NOVAFABRIC_SEAL_DB_PATH names a log that does not exist

    code, output = _verify(capsule)

    assert code == 1
    assert "TAMPERED" not in output


def test_a_removal_an_unseal_record_explains_is_unsealed_not_tampering(home: Path) -> None:
    _seal_into_log(home, RUN)
    capsule = _capsule(home, RUN)
    (capsule / KEPT).mkdir()
    record = UnsealRecord(
        events=[
            UnsealEvent(
                unsealed_at="2026-01-01T00:00:00Z",
                unsealed_by="operator",
                reason="test removal",
                command="nova redact --force-unseal",
                seal_moved_to=KEPT,
                seal_verified_before_removal=True,
            )
        ]
    )
    (capsule / "unseal-record.json").write_text(record.model_dump_json())

    code, output = _verify(capsule)

    assert code == 1
    assert "UNSEALED" in output
    assert "TAMPERED" not in output


def test_a_planted_kept_seal_no_record_names_is_inconsistent_not_clean(home: Path) -> None:
    _seal_into_log(home, RUN)
    capsule = _capsule(home, RUN)
    (capsule / KEPT).mkdir()  # kept directory, but no unseal record names it

    code, output = _verify(capsule)

    assert code == 1
    assert "UNSEALED (inconsistent)" in output
    assert "not sealed with NovaSeal" not in output


def test_run_entries_matches_the_run_id_exactly(home: Path) -> None:
    _seal_into_log(home, RUN)
    log = MerkleLog(home / "log.db", read_only=True)
    try:
        entries: list[dict[str, Any]] = log.run_entries(RUN)
        assert [e["run_id"] for e in entries] == [RUN]
        assert log.run_entries("run-2026") == []  # a prefix is not a match
        assert log.run_entries("") == []
    finally:
        log.close()


# ── the manifest is read only when there is a log to ask about it ────────────


@pytest.fixture
def parsed(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """One entry for every manifest the removed-seal check parsed."""
    seen: list[int] = []
    real = removed_seal.safe_load
    monkeypatch.setattr(removed_seal, "safe_load", lambda raw: seen.append(1) or real(raw))
    return seen


def test_with_no_log_the_manifest_is_not_parsed(home: Path, parsed: list[int]) -> None:
    capsule = _capsule(home, RUN)

    assert removed_seal.removed_seal_finding_here(capsule) is None
    assert removed_seal.removed_seal_not_checked(capsule) is None
    assert parsed == []


def test_with_a_log_the_manifest_is_parsed(home: Path, parsed: list[int]) -> None:
    _seal_into_log(home, RUN)
    capsule = _capsule(home, RUN)

    assert removed_seal.removed_seal_finding_here(capsule) is not None
    assert parsed == [1]


@pytest.mark.parametrize("place", ["postgresql://db.invalid/novaseal", "log-directory"])
def test_a_log_that_cannot_be_ruled_out_is_still_asked_for(
    home: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    (home / "log-directory").mkdir()
    value = place if "://" in place else str(home / place)
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", value)

    assert removed_seal.ConfiguredLog().has_a_log()
    assert removed_seal.removed_seal_not_checked(_capsule(home, RUN)) is not None
