"""The credential warning looks at a bounded amount of text, and says so when that was not all."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import novafabric.trust.keyring as kr
from novafabric.capture import key_notice
from novafabric.capture.key_notice import MAX_CHECKED_CHARS, credential_warning
from novafabric.cli.main import app
from novafabric.registry.service import (
    MAX_NOTE_CHARS,
    ApprovalNoteTooLongError,
    approve_asset,
    register_asset,
)
from novafabric.registry.store import get_connection
from novafabric.serve.app import create_app
from novafabric.spec.validator import validate_spec

# Two pieces: secret scanners reject a literal.
KEY = "sk-ant-" + "api03-" + "Zq7Rt2Lx9Wv4Np6Kd8Hs3Yb5" * 4
KIND = "anthropic-api-key"
NOT_ALL = "too long to check in full for credentials"
TOKEN = "bounded-text-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setattr(kr, "_KEYRING_DIR", tmp_path / "keyring")


@pytest.fixture
def scanned(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The length of every text the rules were run on."""
    lengths: list[int] = []
    real = key_notice.scan_text_rule_ids

    def _count(text: str) -> list[str]:
        lengths.append(len(text))
        return real(text)

    monkeypatch.setattr(key_notice, "scan_text_rule_ids", _count)
    return lengths


@pytest.mark.parametrize(
    "fields",
    [
        # Built in the test: a value here is held by every process that collects the suite.
        lambda: {"description": "word " * 400_000},
        lambda: {"tags": [f"value-{n}" for n in range(200_000)]},
        lambda: {"tags": {f"key-{n}": "" for n in range(200_000)}},
        lambda: {"tags": {"k" * 2_000_000: "x"}},
    ],
    ids=["one-text", "many-values", "many-keys", "one-key"],
)
def test_the_work_does_not_grow_with_the_text(
    fields: Callable[[], dict[str, Any]], scanned: list[int]
) -> None:
    message = credential_warning(fields(), kept_in="it")
    # A value is looked at alone and once more behind its key.
    assert sum(scanned) <= 3 * MAX_CHECKED_CHARS
    assert len(scanned) < 10_000
    assert message is not None and NOT_ALL in message
    assert f"{MAX_CHECKED_CHARS:,}" in message
    assert len(message) < 1_000


def test_a_credential_behind_the_limit_is_not_called_clean() -> None:
    text = "word " * (MAX_CHECKED_CHARS // 5) + KEY
    message = credential_warning({"note": text}, kept_in="it")
    assert message is not None
    assert NOT_ALL in message and "note" in message
    assert "nothing after" in message
    assert KEY not in message


def test_a_field_after_the_limit_is_not_called_clean() -> None:
    message = credential_warning({"a": "word " * MAX_CHECKED_CHARS, "b": KEY}, kept_in="it")
    assert message is not None and "nothing after" in message
    assert KEY not in message


def test_what_was_found_before_the_limit_is_still_named() -> None:
    message = credential_warning({"note": f"{KEY} " + "word " * MAX_CHECKED_CHARS}, kept_in="it")
    assert message is not None
    assert f"note ({KIND})" in message and NOT_ALL in message
    assert KEY not in message


def test_a_text_within_the_limit_is_checked_whole() -> None:
    clean = "word " * 8_000
    assert credential_warning({"note": clean}, kept_in="it") is None
    message = credential_warning({"note": clean + KEY}, kept_in="it")
    assert message is not None and f"note ({KIND})" in message and NOT_ALL not in message


def test_a_key_that_was_not_checked_is_not_printed() -> None:
    message = credential_warning(
        {"tags": {"a": "word " * MAX_CHECKED_CHARS, KEY: "x"}}, kept_in="it"
    )
    assert message is not None and KEY not in message
    long_key = "k" * MAX_CHECKED_CHARS + KEY
    message = credential_warning({"tags": {long_key: "x"}}, kept_in="it")
    assert message is not None and "kkk" not in message and KEY not in message


def _pending(tmp_path: Path, fixtures_dir: Path, db: Path | None = None) -> dict[str, Any]:
    path = tmp_path / "spec.yaml"
    path.write_text((fixtures_dir / "valid_model.yaml").read_text())
    asset = register_asset(validate_spec(path), path, db_path=db)
    conn = get_connection(db)
    conn.execute("UPDATE assets SET status = 'pending_approval'")
    conn.commit()
    conn.close()
    return asset


def _notes(db: Path | None = None) -> list[str]:
    conn = get_connection(db)
    try:
        return [row["note"] for row in conn.execute("SELECT note FROM approvals")]
    finally:
        conn.close()


def test_an_approval_note_has_a_length_limit(
    tmp_path: Path, fixtures_dir: Path, scanned: list[int]
) -> None:
    asset = _pending(tmp_path, fixtures_dir)
    scanned.clear()
    with pytest.raises(ApprovalNoteTooLongError, match=f"{MAX_NOTE_CHARS:,}"):
        approve_asset(asset["name"], asset["version"], "a", note="n" * (MAX_NOTE_CHARS + 1))
    assert scanned == [] and _notes() == []
    approve_asset(asset["name"], asset["version"], "a", note="n" * MAX_NOTE_CHARS)
    assert _notes() == ["n" * MAX_NOTE_CHARS]


def test_nova_approve_refuses_a_note_that_is_too_long(tmp_path: Path, fixtures_dir: Path) -> None:
    asset = _pending(tmp_path, fixtures_dir)
    ref = f"{asset['name']}@{asset['version']}"
    result = CliRunner().invoke(app, ["approve", ref, "--note", "n" * (MAX_NOTE_CHARS + 1)])
    assert result.exit_code == 1, result.output
    assert f"{MAX_NOTE_CHARS:,} characters" in " ".join(result.output.split())
    assert _notes() == []


def test_the_dashboard_refuses_a_note_that_is_too_long(tmp_path: Path, fixtures_dir: Path) -> None:
    db = tmp_path / "r.db"
    asset = _pending(tmp_path, fixtures_dir, db)
    client = TestClient(create_app(token=TOKEN, capsule_dir=tmp_path, db_path=db))
    body = {"role": "reviewer", "actor": "a", "confirmed": True}
    url = f"/api/assets/{asset['id']}/approve"
    refused = client.post(url, headers=HEADERS, json={**body, "note": "n" * (MAX_NOTE_CHARS + 1)})
    assert refused.status_code == 400, refused.text
    assert f"{MAX_NOTE_CHARS:,} characters" in refused.json()["detail"]
    assert _notes(db) == []
    taken = client.post(url, headers=HEADERS, json={**body, "note": "n" * MAX_NOTE_CHARS})
    assert taken.status_code == 200, taken.text


@pytest.mark.parametrize("route", ["/api/assets", "/api/assets/register-from-yaml"])
def test_registering_a_long_text_says_that_it_was_not_checked_whole(
    tmp_path: Path, fixtures_dir: Path, route: str, scanned: list[int]
) -> None:
    client = TestClient(create_app(token=TOKEN, capsule_dir=tmp_path, db_path=tmp_path / "r.db"))
    spec = yaml.safe_load((fixtures_dir / "valid_model.yaml").read_text())
    spec["description"] = "a" * 300_000 + KEY
    body = {"spec_yaml": yaml.safe_dump(spec), "confirmed": True}
    response = client.post(route, headers=HEADERS, json=body)
    assert response.status_code == 200, response.text
    (warning,) = response.json()["warnings"]
    assert NOT_ALL in warning and "description" in warning
    assert KEY not in response.text
    assert sum(scanned) <= 3 * MAX_CHECKED_CHARS
