"""With the log in Postgres a removed seal is not looked for, and every command says so."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.assure.integrity import check_integrity
from novafabric.cli.main import app
from novafabric.forensics.source_check import check_sources
from novafabric.trust.novaseal.removed_seal import LOG_NOT_CHECKED, removed_seal_not_checked

RUN = "run-2026-0801"
_SECRET = "not-a-" + "real-pw"


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", f"postgresql://nova:{_SECRET}@db.invalid/seals")
    directory = tmp_path / "runs" / RUN
    directory.mkdir(parents=True)
    (directory / "capsule.yaml").write_text(json.dumps({"run_id": RUN}))
    return directory


def test_verify_says_the_log_was_not_checked(capsule: Path) -> None:
    result = CliRunner().invoke(app, ["verify", str(capsule)])

    assert result.exit_code == 1
    text = " ".join(result.output.split())
    assert LOG_NOT_CHECKED in text
    assert "was not sealed with NovaSeal" not in text
    assert _SECRET not in text


def test_verify_json_says_it_too(capsule: Path) -> None:
    result = CliRunner().invoke(app, ["verify", str(capsule), "--json"])

    assert result.exit_code == 1
    answer = json.loads(result.output)
    assert (answer["valid"], answer["sealed"]) == (False, False)
    assert answer["removed_seal_not_checked"] == LOG_NOT_CHECKED


def test_assure_and_the_forensics_timeline_say_it(capsule: Path) -> None:
    integrity = check_integrity(capsule)
    [source] = check_sources([RUN], capsule.parent)

    assert (integrity.state, integrity.reasons) == ("unsealed", [LOG_NOT_CHECKED])
    assert source.status == "unsealed"
    assert LOG_NOT_CHECKED in (source.detail or "")


def test_nothing_is_added_when_the_log_is_a_file(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(tmp_path / "log.db"))

    assert removed_seal_not_checked(capsule) is None
    assert "removed_seal_not_checked" not in json.loads(
        CliRunner().invoke(app, ["verify", str(capsule), "--json"]).output
    )


def test_nothing_is_added_when_a_kept_seal_already_tells(capsule: Path) -> None:
    (capsule / ".seal.unsealed-20260101T000000Z").mkdir()

    assert removed_seal_not_checked(capsule) is None
