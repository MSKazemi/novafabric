"""``POST /api/runs/{id}/verify`` names the sealed manifest it checked, as ``nova verify --json`` does.

Every answer here is compared with the command line's for the same directory, so the two
cannot drift apart. The digest is the ``capsule_id`` the seal records, and it comes from
the read whose signature was checked.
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

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.cli.main import app as cli_app  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.trust.novaseal import capsule_verify  # noqa: E402

TOKEN = "test-token-run-verify-digest"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
DIGEST = "sealed_manifest_digest"
STATUS = "sealed_manifest_digest_status"
KEPT = ".seal.unsealed-20260101T000000Z"


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A really sealed capsule in the served store; this host's log holds its seal."""
    seal_home(tmp_path / "home", monkeypatch)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    return sealed_capsule(tmp_path / "runs" / "c")


def _logged_id(capsule: Path) -> str:
    entry = json.loads((capsule / ".seal" / "log-entry.json").read_text())
    return "sha256:" + str(entry["entry"]["capsule_id"])


def _route(capsule: Path) -> dict[str, Any]:
    app = create_app(token=TOKEN, capsule_dir=capsule.parent, db_path=capsule.parents[1] / "r.db")
    response = TestClient(app).post(f"/api/runs/{capsule.name}/verify", headers=HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


def _checked(capsule: Path, digest: str | None, status: str) -> dict[str, Any]:
    """The route's answer, once it and the command line both gave *digest* and *status*."""
    body = _route(capsule)
    assert (body[DIGEST], body[STATUS]) == (digest, status)
    cli = json.loads(CliRunner().invoke(cli_app, ["verify", str(capsule), "--json"]).stdout)
    assert (cli[DIGEST], cli[STATUS]) == (digest, status)
    assert body["sealed"] is cli["sealed"]
    return body


def _another_run(capsule: Path) -> None:
    """Rename the run in the manifest, so the log of this host does not name it."""
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest["run_id"] = "a-run-the-log-does-not-name"
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))


def test_a_sealed_capsule_gives_the_digest_the_seal_logged(capsule: Path) -> None:
    assert _checked(capsule, _logged_id(capsule), "signed")["valid"] is True


def test_a_file_edited_after_sealing_keeps_the_digest_but_is_not_valid(capsule: Path) -> None:
    with (capsule / "model-calls.jsonl").open("a") as stream:
        stream.write("{}\n")
    assert _checked(capsule, _logged_id(capsule), "signed")["valid"] is False


def test_a_signature_that_does_not_verify_gives_no_digest(capsule: Path) -> None:
    other = sealed_capsule(capsule.parent / "other", {"notes.txt": "another manifest\n"})
    envelope = capsule / ".seal" / "manifest.dsse"
    forged = json.loads(envelope.read_text())
    forged["payload"] = json.loads((other / ".seal" / "manifest.dsse").read_text())["payload"]
    envelope.write_text(json.dumps(forged))
    assert _checked(capsule, None, "seal_invalid")["valid"] is False


def test_a_seal_replaced_during_the_check_gives_no_digest(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The signature check sees another capsule's seal; every other read sees this one's."""
    other = sealed_capsule(capsule.parent / "other", {"notes.txt": "another manifest\n"})
    real, moved = capsule_verify.verify_seal_dir, tmp_path / "moved"

    def swapped(seal_dir: Any, **kwargs: Any) -> Any:
        (capsule / ".seal").rename(moved)
        shutil.copytree(other / ".seal", capsule / ".seal")
        try:
            return real(seal_dir, **kwargs)
        finally:
            shutil.rmtree(capsule / ".seal")
            moved.rename(capsule / ".seal")

    monkeypatch.setattr(capsule_verify, "verify_seal_dir", swapped)
    assert _checked(capsule, None, "changed_during_check")["valid"] is False


def test_a_capsule_never_sealed_says_not_sealed(capsule: Path) -> None:
    shutil.rmtree(capsule / ".seal")
    _another_run(capsule)
    assert "tampered" not in _checked(capsule, None, "not_sealed")


def test_a_deleted_seal_the_log_still_holds_is_a_removed_seal(capsule: Path) -> None:
    shutil.rmtree(capsule / ".seal")
    body = _checked(capsule, None, "seal_removed")
    assert body["tampered"] is True
    assert "tampering" in body["message"]


def _unread_log(how: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Configure a NovaSeal log that is not, or cannot be, read."""
    damaged = tmp_path / "damaged.db"
    damaged.write_bytes(b"this is not a database" * 100)
    location = "postgresql://db.invalid/seals" if how == "postgres" else str(damaged)
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", location)


@pytest.mark.parametrize("how", ["postgres", "damaged"])
def test_a_log_that_was_not_read_does_not_say_never_sealed(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    shutil.rmtree(capsule / ".seal")
    _unread_log(how, tmp_path, monkeypatch)
    body = _checked(capsule, None, "removal_not_checked")
    assert "tampered" not in body
    assert "db.invalid" not in json.dumps(body)
    assert str(tmp_path) not in json.dumps(body)


@pytest.mark.parametrize("record", [None, "{not json"])
def test_a_kept_seal_that_no_record_names_is_a_removed_seal(
    capsule: Path, record: str | None
) -> None:
    (capsule / ".seal").rename(capsule / KEPT)
    if record is not None:
        (capsule / "unseal-record.json").write_text(record)
    _checked(capsule, None, "seal_removed")


def test_a_seal_removed_on_purpose_is_a_capsule_without_a_seal(capsule: Path) -> None:
    done = CliRunner().invoke(
        cli_app, ["redact", str(capsule), "--force-unseal", "--rationale", "leaked key"]
    )
    assert done.exit_code == 0, done.output
    assert _checked(capsule, None, "not_sealed")["unsealed"] is True


def test_an_unusable_seal_config_names_no_manifest(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "broken.yaml"
    broken.write_text("profile: no-such-profile\n")
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(broken))
    body = _route(capsule)
    assert body["valid"] is False
    assert not {DIGEST, STATUS} & body.keys()


def test_a_check_that_failed_to_run_names_no_manifest(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("no answer")

    monkeypatch.setattr(capsule_verify, "verify_capsule", fails)
    body = _route(capsule)
    assert body["valid"] is False
    assert not {DIGEST, STATUS} & body.keys()
