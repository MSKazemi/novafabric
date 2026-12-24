"""A NovaSeal log that cannot be opened or read is said to be not checked, on every surface.

Without the log nothing here can tell a capsule whose seal was deleted from one that was
never sealed. A log in Postgres was already named; a damaged file, or one this user may
not read, was passed over in silence.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
from _sealed_capsule import seal_home, sealed_capsule
from typer.testing import CliRunner

from novafabric.assure.integrity import check_integrity
from novafabric.cli.main import app
from novafabric.forensics.source_check import check_sources
from novafabric.trust.novaseal import merkle
from novafabric.trust.novaseal.removed_seal import (
    LOG_NOT_CHECKED,
    LOG_NOT_READ,
    ConfiguredLog,
    removed_seal_not_checked,
)

UNREADABLE = ["damaged", "damaged pages", "no permission", "a directory"]


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A capsule whose seal was deleted, beside the log that holds the seal."""
    seal_home(tmp_path / "home", monkeypatch)
    directory = sealed_capsule(tmp_path / "runs" / "one")
    shutil.rmtree(directory / ".seal")
    return directory


def _make_unreadable(how: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path / "copy" / "log.db"
    log.parent.mkdir()
    shutil.copy(tmp_path / "home" / "novaseal-merkle.db", log)
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(log))
    if how == "damaged":
        log.write_bytes(b"this is not a database" * 100)
    elif how == "damaged pages":
        data = log.read_bytes()
        log.write_bytes(data[:4096] + b"\xff" * (len(data) - 4096))  # the header still reads
    elif how == "a directory":
        log.unlink()
        log.mkdir()
    else:
        if os.geteuid() == 0:
            pytest.skip("root reads every file")
        log.chmod(0)
    return log


@pytest.mark.parametrize("how", UNREADABLE)
def test_every_command_says_that_the_log_was_not_read(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    log = _make_unreadable(how, tmp_path, monkeypatch)

    integrity = check_integrity(capsule)
    [source] = check_sources([capsule.name], capsule.parent)
    text = CliRunner().invoke(app, ["verify", str(capsule)])
    answer = json.loads(CliRunner().invoke(app, ["verify", str(capsule), "--json"]).stdout)

    assert (integrity.state, integrity.reasons) == ("unsealed", [LOG_NOT_READ])
    assert (source.status, source.detail) == ("unsealed", f"no .seal/ directory; {LOG_NOT_READ}")
    said = " ".join(text.output.split())
    assert text.exit_code == 1
    assert LOG_NOT_READ in said
    assert "was not sealed with NovaSeal" not in said
    assert str(log) not in said
    assert answer["removed_seal_not_checked"] == LOG_NOT_READ
    assert answer["sealed_manifest_digest_status"] == "removal_not_checked"
    assert "tampered" not in answer


def test_the_verify_route_says_it_too(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    log = _make_unreadable("damaged", tmp_path, monkeypatch)
    token = "test-token-" + "1234567890abcdef"
    served = create_app(
        token=token, capsule_dir=capsule.parent, db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(served) as client:
        response = client.post(
            f"/api/runs/{capsule.name}/verify",
            headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"},
        )

    answer = response.json()
    assert answer["sealed"] is False
    assert "tampered" not in answer
    assert answer["message"] == f"No .seal/ directory. Not checked: {LOG_NOT_READ}."
    assert str(log) not in response.text


def test_a_log_that_was_read_adds_nothing(capsule: Path, tmp_path: Path) -> None:
    never = tmp_path / "runs" / "never"
    never.mkdir()
    (never / "capsule.yaml").write_text(json.dumps({"run_id": "a-run-the-log-does-not-name"}))

    assert removed_seal_not_checked(never) is None
    assert check_integrity(never).reasons == []
    assert check_integrity(capsule).state == "seal_invalid"  # its seal is in the log


def test_a_host_with_no_log_adds_nothing(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(tmp_path / "none" / "log.db"))

    assert removed_seal_not_checked(capsule) is None
    assert check_integrity(capsule).reasons == []


def test_a_timeline_still_reads_the_log_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seal_home(tmp_path / "home", monkeypatch)
    sealed_capsule(tmp_path / "runs" / "sealed")
    names = [f"never-{n}" for n in range(5)]
    for name in names:
        (tmp_path / "runs" / name).mkdir()
        (tmp_path / "runs" / name / "capsule.yaml").write_text(json.dumps({"run_id": name}))
    opened: list[object] = []
    open_log = merkle.open_existing_merkle_log

    def _open(location: object, **options: object) -> object:
        opened.append(location)
        return open_log(location, **options)  # type: ignore[arg-type]

    monkeypatch.setattr(merkle, "open_existing_merkle_log", _open)

    checks = check_sources(names, tmp_path / "runs")

    assert {check.detail for check in checks} == {"no .seal/ directory"}
    assert len(opened) == 1


def test_a_shared_read_says_that_a_postgres_log_was_not_checked(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", "postgresql://db.invalid/seals")

    assert removed_seal_not_checked(capsule, ConfiguredLog()) == LOG_NOT_CHECKED
