"""The verify and summary answers name the sealed manifest they are about.

The digest is the ``capsule_id`` the seal's own log entry records: the SHA-256 of the
signed payload. It is taken from the bytes that were checked, never from a second read.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from novafabric.mcp.evidence_tools import EvidenceScope, EvidenceToolError
from novafabric.trust.novaseal import capsule_verify

from .conftest import PROMPT, seal, write_capsule

Sealer = Callable[[Path, str], Path]
DIGEST = "sealed_manifest_digest"
STATUS = "sealed_manifest_digest_status"


def _scope(runs: Path) -> EvidenceScope:
    return EvidenceScope.from_paths([runs])


def _logged_id(capsule: Path) -> str:
    entry = json.loads((capsule / ".seal" / "log-entry.json").read_text())
    return "sha256:" + str(entry["entry"]["capsule_id"])


def _answers(runs: Path, name: str) -> list[dict[str, Any]]:
    scope = _scope(runs)
    return [scope.get_capsule_summary(name), scope.verify_capsule(name)]


def _assert_no_digest(answer: dict[str, Any], status: str) -> None:
    assert (answer[DIGEST], answer[STATUS]) == (None, status)


def test_both_answers_give_the_digest_the_seal_logged(runs: Path, sealed: Sealer) -> None:
    one, two = sealed(runs, "one"), sealed(runs, "two")
    for capsule in (one, two):
        for answer in _answers(runs, capsule.name):
            assert (answer[DIGEST], answer[STATUS]) == (_logged_id(capsule), "signed")
            assert PROMPT not in json.dumps(answer)
    assert _logged_id(one) != _logged_id(two)


def test_an_unsealed_capsule_says_not_sealed(runs: Path) -> None:
    write_capsule(runs, "plain")
    for answer in _answers(runs, "plain"):
        _assert_no_digest(answer, "not_sealed")


def test_an_edited_evidence_file_keeps_the_signed_digest_but_is_not_valid(
    runs: Path, sealed: Sealer
) -> None:
    capsule = sealed(runs, "c")
    (capsule / "model-calls.jsonl").write_text("{}\n")
    report = _scope(runs).verify_capsule("c")
    assert report["valid"] is False
    assert (report[DIGEST], report[STATUS]) == (_logged_id(capsule), "signed")


def test_an_edited_logged_id_is_never_returned(runs: Path, sealed: Sealer) -> None:
    capsule = sealed(runs, "c")
    expected = _logged_id(capsule)
    log_entry = capsule / ".seal" / "log-entry.json"
    data = json.loads(log_entry.read_text())
    data["entry"]["capsule_id"] = "0" * 64
    log_entry.write_text(json.dumps(data))
    report = _scope(runs).verify_capsule("c")
    assert report["valid"] is False
    assert report[DIGEST] == expected


def test_a_signature_that_does_not_verify_gives_no_digest(runs: Path, sealed: Sealer) -> None:
    capsule, other = sealed(runs, "c"), sealed(runs, "other")
    envelope = capsule / ".seal" / "manifest.dsse"
    forged = json.loads(envelope.read_text())
    forged["payload"] = json.loads((other / ".seal" / "manifest.dsse").read_text())["payload"]
    envelope.write_text(json.dumps(forged))
    scope = _scope(runs)
    report = scope.verify_capsule("c")
    assert report["valid"] is False
    _assert_no_digest(report, "seal_invalid")
    with pytest.raises(EvidenceToolError) as refused:
        scope.get_capsule_summary("c")
    assert refused.value.code == "capsule_unreadable"


@pytest.mark.parametrize("how", ["emptied", "linked"])
def test_a_seal_with_no_signed_manifest_gives_no_digest(
    runs: Path, tmp_path: Path, sealed: Sealer, how: str
) -> None:
    capsule = sealed(runs, "c")
    moved = tmp_path / "moved-seal"
    (capsule / ".seal").rename(moved)
    if how == "emptied":
        (capsule / ".seal").mkdir()
    else:
        (capsule / ".seal").symlink_to(moved)
    _assert_no_digest(_scope(runs).verify_capsule("c"), "seal_invalid")
    if how == "linked":
        with pytest.raises(EvidenceToolError) as refused:
            _scope(runs).get_capsule_summary("c")
        assert refused.value.code == "capsule_unreadable"
    else:
        _assert_no_digest(_scope(runs).get_capsule_summary("c"), "seal_invalid")


def test_a_removed_seal_is_not_called_never_sealed(runs: Path, sealed: Sealer) -> None:
    capsule = sealed(runs, "c")
    (capsule / ".seal").rename(capsule / ".seal.unsealed-20260101T000000Z")
    for answer in _answers(runs, "c"):
        assert answer["tampered"] is True
        _assert_no_digest(answer, "seal_removed")


_LOG_PASSWORD = "not-a-" + "real-pw"


def _unread_log(how: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Configure a NovaSeal log that this server does not or cannot read."""
    if how == "postgres":
        location = f"postgresql://nova:{_LOG_PASSWORD}@db.invalid/seals"
    else:
        (tmp_path / "damaged.db").write_bytes(b"this is not a database" * 100)
        location = str(tmp_path / "damaged.db")
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", location)


@pytest.mark.parametrize("how", ["postgres", "damaged"])
def test_a_log_that_was_not_read_does_not_say_never_sealed(
    runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    write_capsule(runs, "plain")
    _unread_log(how, tmp_path, monkeypatch)
    for answer in _answers(runs, "plain"):
        _assert_no_digest(answer, "removal_not_checked")
        assert answer["sealed"] is False
        assert "tampered" not in answer  # what was not checked is not a finding
        assert _LOG_PASSWORD not in json.dumps(answer)
        assert "db.invalid" not in json.dumps(answer)


def test_a_log_that_is_not_there_leaves_nothing_unchecked(
    runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_capsule(runs, "plain")
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(tmp_path / "never-made.db"))
    for answer in _answers(runs, "plain"):
        _assert_no_digest(answer, "not_sealed")
    assert not (tmp_path / "never-made.db").exists()


def test_a_log_that_was_read_and_does_not_name_the_run_says_not_sealed(
    runs: Path, tmp_path: Path, sealed: Sealer, monkeypatch: pytest.MonkeyPatch
) -> None:
    sealed(runs, "other")
    write_capsule(runs, "plain")
    log = tmp_path / "seal-work" / "other-merkle.db"
    assert log.is_file()
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(log))
    for answer in _answers(runs, "plain"):
        _assert_no_digest(answer, "not_sealed")


@pytest.mark.parametrize("how", ["postgres", "damaged"])
def test_what_the_capsule_itself_tells_needs_no_log(
    runs: Path, tmp_path: Path, sealed: Sealer, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """A recorded removal, a kept seal nothing names and a present seal keep their status."""
    kept = ".seal.unsealed-20260101T000000Z"
    signed, renamed, on_purpose = (sealed(runs, name) for name in ("one", "two", "three"))
    for capsule in (renamed, on_purpose):
        (capsule / ".seal").rename(capsule / kept)
    event = {
        "unsealed_at": "2026-01-01T00:00:00Z",
        "unsealed_by": "alice",
        "reason": "leaked key",
        "command": "nova redact",
        "seal_moved_to": kept,
        "seal_verified_before_removal": True,
    }
    (on_purpose / "unseal-record.json").write_text(json.dumps({"events": [event]}))
    _unread_log(how, tmp_path, monkeypatch)
    for capsule, status in (
        (signed, "signed"),
        (renamed, "seal_removed"),
        (on_purpose, "not_sealed"),
    ):
        for answer in _answers(runs, capsule.name):
            assert answer[STATUS] == status, capsule.name


def test_a_linked_envelope_is_not_followed_for_its_digest(
    runs: Path, tmp_path: Path, sealed: Sealer
) -> None:
    capsule = sealed(runs, "c")
    envelope = capsule / ".seal" / "manifest.dsse"
    outside = tmp_path / "outside.dsse"
    envelope.rename(outside)
    envelope.symlink_to(outside)
    report = _scope(runs).verify_capsule("c")
    assert report["valid"] is False
    _assert_no_digest(report, "seal_invalid")


def test_no_digest_for_a_capsule_outside_the_scope(
    runs: Path, tmp_path: Path, sealed: Sealer
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = sealed(outside, "secret")
    (runs / "link").symlink_to(target)
    scope = _scope(runs)
    for name, code in (
        ("../outside/secret", "invalid_argument"),
        (str(target), "invalid_argument"),
        ("link", "outside_scope"),
        ("secret", "capsule_not_found"),
    ):
        for tool in (scope.get_capsule_summary, scope.verify_capsule):
            with pytest.raises(EvidenceToolError) as refused:
                tool(name)
            assert refused.value.code == code
            assert _logged_id(target).removeprefix("sha256:") not in str(refused.value)


def test_a_seal_swapped_during_the_check_gives_no_digest(
    runs: Path, tmp_path: Path, sealed: Sealer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The signature check sees another capsule's seal; every other read sees this one's."""
    capsule, other = sealed(runs, "c"), sealed(runs, "other")
    real = capsule_verify.verify_seal_dir
    kept = tmp_path / "kept-seal"

    def swapped(seal_dir: Any, **kwargs: Any) -> Any:
        (capsule / ".seal").rename(kept)
        shutil.copytree(other / ".seal", capsule / ".seal")
        try:
            return real(seal_dir, **kwargs)
        finally:
            shutil.rmtree(capsule / ".seal")
            kept.rename(capsule / ".seal")

    monkeypatch.setattr(capsule_verify, "verify_seal_dir", swapped)
    report = _scope(runs).verify_capsule("c")
    assert report["valid"] is False
    assert any("changed while it was being verified" in e for e in report["errors"])
    _assert_no_digest(report, "changed_during_check")


def test_a_capsule_resealed_after_the_check_keeps_the_digest_that_was_checked(
    runs: Path, tmp_path: Path, sealed: Sealer, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = sealed(runs, "c")
    checked = _logged_id(capsule)
    real = capsule_verify.verify_capsule

    def then_resealed(directory: Path, *args: Any, **kwargs: Any) -> Any:
        report = real(directory, *args, **kwargs)
        shutil.rmtree(capsule / ".seal")
        (capsule / "model-calls.jsonl").write_text("{}\n")
        seal(capsule, tmp_path / "again")
        return report

    monkeypatch.setattr(capsule_verify, "verify_capsule", then_resealed)
    report = _scope(runs).verify_capsule("c")
    assert _logged_id(capsule) != checked
    assert (report["valid"], report[DIGEST]) == (True, checked)
