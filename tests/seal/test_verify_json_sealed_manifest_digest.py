"""``nova verify --json`` names the sealed manifest it checked, as the MCP server does.

The digest is the ``capsule_id`` the seal's own log entry records: the SHA-256 of the
signed payload. It comes from the read whose signature was checked, never a second one.
Every check here also asks the MCP evidence server, so the two answers cannot drift apart.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from _sealed_capsule import seal_home, sealed_capsule
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.mcp.evidence_tools import EvidenceScope
from novafabric.trust.novaseal import capsule_verify
from novafabric.trust.novaseal.removed_seal import LOG_NOT_CHECKED, LOG_NOT_READ

DIGEST = "sealed_manifest_digest"
STATUS = "sealed_manifest_digest_status"
RUNNER = CliRunner()


@pytest.fixture
def runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty capsule store beside a home with a local sealer."""
    seal_home(tmp_path / "home", monkeypatch)
    directory = tmp_path / "runs"
    directory.mkdir()
    return directory


def _logged_id(capsule: Path) -> str:
    entry = json.loads((capsule / ".seal" / "log-entry.json").read_text())
    return "sha256:" + str(entry["entry"]["capsule_id"])


def _verify(capsule: Path, *extra: str) -> tuple[int, dict[str, Any]]:
    done = RUNNER.invoke(app, ["verify", str(capsule), "--json", *extra])
    assert done.exception is None or isinstance(done.exception, SystemExit), done.output
    return done.exit_code, json.loads(done.stdout)


def _checked(capsule: Path, digest: str | None, status: str, *, valid: bool = False) -> dict[str, Any]:
    """The JSON report of *capsule*, after the digest checks both surfaces must pass."""
    code, report = _verify(capsule)
    assert (report[DIGEST], report[STATUS]) == (digest, status)
    assert (report["valid"], code) == (valid, 0 if valid else 1)
    mcp = EvidenceScope.from_paths([capsule.parent]).verify_capsule(capsule.name)
    assert (mcp[DIGEST], mcp[STATUS]) == (digest, status)
    return report


def test_a_sealed_capsule_gives_the_digest_the_seal_logged(runs: Path) -> None:
    one = sealed_capsule(runs / "one")
    two = sealed_capsule(runs / "two", {"notes.txt": "another manifest\n"})
    assert _logged_id(one) != _logged_id(two)
    for capsule in (one, two):
        _checked(capsule, _logged_id(capsule), "signed", valid=True)


def test_a_capsule_never_sealed_says_not_sealed(runs: Path) -> None:
    capsule = sealed_capsule(runs / "elsewhere")
    plain = runs / "plain"
    shutil.copytree(capsule, plain, ignore=shutil.ignore_patterns(".seal"))
    manifest = yaml.safe_load((plain / "capsule.yaml").read_text())
    manifest["run_id"] = "a-run-the-log-does-not-name"
    (plain / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    report = _checked(plain, None, "not_sealed")
    assert "tampered" not in report


def _unread_log(how: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Configure a NovaSeal log that is not, or cannot be, read."""
    damaged = tmp_path / "damaged.db"
    damaged.write_bytes(b"this is not a database" * 100)
    location = "postgresql://db.invalid/seals" if how == "postgres" else str(damaged)
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", location)


@pytest.mark.parametrize("how", ["postgres", "damaged"])
def test_a_log_that_was_not_read_does_not_say_never_sealed(
    runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """The seal was deleted, and nothing here can tell: that is said, and is no finding."""
    capsule = sealed_capsule(runs / "c")
    shutil.rmtree(capsule / ".seal")
    _unread_log(how, tmp_path, monkeypatch)
    report = _checked(capsule, None, "removal_not_checked")
    assert "tampered" not in report
    assert report["removed_seal_not_checked"] == (
        LOG_NOT_CHECKED if how == "postgres" else LOG_NOT_READ
    )


@pytest.mark.parametrize("how", ["renamed", "deleted"])
def test_a_removed_seal_is_not_called_never_sealed(runs: Path, how: str) -> None:
    """Renamed: a kept seal nothing names. Deleted: this host's log still holds the seal."""
    capsule = sealed_capsule(runs / "c")
    if how == "renamed":
        (capsule / ".seal").rename(capsule / ".seal.unsealed-20260101T000000Z")
    else:
        shutil.rmtree(capsule / ".seal")
    _checked(capsule, None, "seal_removed")


def test_a_kept_seal_beside_an_unreadable_record_is_a_removed_seal(runs: Path) -> None:
    capsule = sealed_capsule(runs / "c")
    (capsule / ".seal").rename(capsule / ".seal.unsealed-20260101T000000Z")
    (capsule / "unseal-record.json").write_text("{not json")
    _checked(capsule, None, "seal_removed")


def test_a_seal_removed_on_purpose_is_a_capsule_without_a_seal(runs: Path) -> None:
    capsule = sealed_capsule(runs / "c")
    done = RUNNER.invoke(
        app, ["redact", str(capsule), "--force-unseal", "--rationale", "leaked key"]
    )
    assert done.exit_code == 0, done.output
    report = _checked(capsule, None, "not_sealed")
    assert report["unsealed"] is True
    assert report["unseal"]["reason"] == "leaked key"


@pytest.mark.parametrize("seal_kept", [False, True])
def test_a_capture_that_stopped_part_way_carries_the_fields_too(
    runs: Path, seal_kept: bool
) -> None:
    capsule = sealed_capsule(runs / "c")
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest["run_id"] = "a-run-the-log-does-not-name"
    manifest["metadata"] = {"capture_incomplete": "stopped before the final manifest"}
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    if seal_kept:
        (capsule / ".seal").rename(capsule / ".seal.unsealed-20260101T000000Z")
    else:
        shutil.rmtree(capsule / ".seal")
    report = _checked(capsule, None, "seal_removed" if seal_kept else "not_sealed")
    assert report["capture_incomplete"] is True


def test_a_signature_that_does_not_verify_gives_no_digest(runs: Path) -> None:
    capsule = sealed_capsule(runs / "c")
    other = sealed_capsule(runs / "other", {"notes.txt": "another manifest\n"})
    envelope = capsule / ".seal" / "manifest.dsse"
    forged = json.loads(envelope.read_text())
    forged["payload"] = json.loads((other / ".seal" / "manifest.dsse").read_text())["payload"]
    envelope.write_text(json.dumps(forged))
    report = _checked(capsule, None, "seal_invalid")
    assert report["signature_ok"] is False


@pytest.mark.parametrize("how", ["emptied", "linked", "linked-envelope"])
def test_a_seal_with_no_signed_manifest_of_its_own_gives_no_digest(
    runs: Path, tmp_path: Path, how: str
) -> None:
    capsule = sealed_capsule(runs / "c")
    seal_dir, moved = capsule / ".seal", tmp_path / "moved"
    if how == "linked-envelope":
        (seal_dir / "manifest.dsse").rename(moved)
        (seal_dir / "manifest.dsse").symlink_to(moved)
    else:
        seal_dir.rename(moved)
        if how == "emptied":
            seal_dir.mkdir()
        else:
            seal_dir.symlink_to(moved)
    _checked(capsule, None, "seal_invalid")


def test_a_file_edited_after_sealing_keeps_the_signed_digest_but_is_not_valid(
    runs: Path,
) -> None:
    capsule = sealed_capsule(runs / "c")
    with (capsule / "model-calls.jsonl").open("a") as stream:
        stream.write("{}\n")
    report = _checked(capsule, _logged_id(capsule), "signed")
    assert report["signature_ok"] is True
    assert report["capsule_binding_ok"] is False


def test_an_edited_logged_id_is_never_returned(runs: Path) -> None:
    capsule = sealed_capsule(runs / "c")
    signed = _logged_id(capsule)
    log_entry = capsule / ".seal" / "log-entry.json"
    data = json.loads(log_entry.read_text())
    data["entry"]["capsule_id"] = "0" * 64
    log_entry.write_text(json.dumps(data))
    _checked(capsule, signed, "signed")


def test_a_seal_replaced_during_the_check_gives_no_digest(
    runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The signature check sees another capsule's seal; every other read sees this one's."""
    capsule = sealed_capsule(runs / "c")
    other = sealed_capsule(runs / "other", {"notes.txt": "another manifest\n"})
    real, kept = capsule_verify.verify_seal_dir, tmp_path / "kept-seal"

    def swapped(seal_dir: Any, **kwargs: Any) -> Any:
        (capsule / ".seal").rename(kept)
        shutil.copytree(other / ".seal", capsule / ".seal")
        try:
            return real(seal_dir, **kwargs)
        finally:
            shutil.rmtree(capsule / ".seal")
            kept.rename(capsule / ".seal")

    monkeypatch.setattr(capsule_verify, "verify_seal_dir", swapped)
    report = _checked(capsule, None, "changed_during_check")
    assert any("changed while it was being verified" in e for e in report["errors"])


@pytest.mark.parametrize("after", ["resealed", "removed"])
def test_a_seal_changed_after_the_check_does_not_change_the_answer(
    runs: Path, monkeypatch: pytest.MonkeyPatch, after: str
) -> None:
    """The answer is about the read that was checked; the directory is not asked again."""
    capsule = sealed_capsule(runs / "c")
    other = sealed_capsule(runs / "other", {"notes.txt": "another manifest\n"})
    checked = _logged_id(capsule)
    real = capsule_verify.verify_capsule

    def then_changed(directory: Path, *args: Any, **kwargs: Any) -> Any:
        report = real(directory, *args, **kwargs)
        shutil.rmtree(capsule / ".seal")
        if after == "resealed":
            shutil.copytree(other / ".seal", capsule / ".seal")
        return report

    monkeypatch.setattr(capsule_verify, "verify_capsule", then_changed)
    code, report = _verify(capsule)
    assert (code, report["valid"]) == (0, True)
    assert (report[DIGEST], report[STATUS]) == (checked, "signed")


def test_a_seal_that_failed_and_then_vanished_is_not_called_unsealed(
    runs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = sealed_capsule(runs / "c")
    (capsule / ".seal" / "manifest.dsse").write_text("{}")
    real = capsule_verify.verify_capsule

    def then_gone(directory: Path, *args: Any, **kwargs: Any) -> Any:
        report = real(directory, *args, **kwargs)
        shutil.rmtree(capsule / ".seal")
        return report

    monkeypatch.setattr(capsule_verify, "verify_capsule", then_gone)
    report = _verify(capsule)[1]
    assert (report["sealed"], report[DIGEST], report[STATUS]) == (True, None, "seal_invalid")


def test_a_check_that_never_ran_names_no_manifest(runs: Path, tmp_path: Path) -> None:
    capsule = sealed_capsule(runs / "c")
    broken = tmp_path / "broken.yaml"
    broken.write_text("profile: no-such-profile\n")
    for target, extra in ((runs / "absent", ()), (capsule, ("--seal-config", str(broken)))):
        code, report = _verify(target, *extra)
        assert (code, report["valid"]) == (1, False)
        assert "error" in report
        assert not {DIGEST, STATUS} & report.keys()


def test_the_text_report_does_not_change(runs: Path) -> None:
    capsule = sealed_capsule(runs / "c")
    done = RUNNER.invoke(app, ["verify", str(capsule)])
    assert done.exit_code == 0, done.output
    assert _logged_id(capsule).removeprefix("sha256:") not in done.output
