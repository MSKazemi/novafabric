"""Text a person types into stored evidence is kept as written, and the author is told
when it looks like it holds a credential: the field and the kind, never the value."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import novafabric.trust.keyring as kr
from novafabric.capture.key_notice import credential_warning
from novafabric.cli.main import app
from novafabric.registry.service import get_asset, register_asset
from novafabric.serve.app import create_app
from novafabric.spec.validator import validate_spec

runner = CliRunner()

# Two pieces: secret scanners reject a literal.
KEY = "sk-ant-" + "api03-" + "Zq7Rt2Lx9Wv4Np6Kd8Hs3Yb5" * 4
KIND = "anthropic-api-key"
TOKEN = "stored-text-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setattr(kr, "_KEYRING_DIR", tmp_path / "keyring")


def _spec_text(fixtures_dir: Path, **changes: object) -> str:
    spec = yaml.safe_load((fixtures_dir / "valid_model.yaml").read_text())
    return yaml.safe_dump({**spec, **changes})


def _spec_file(tmp_path: Path, fixtures_dir: Path, **changes: object) -> Path:
    path = tmp_path / "spec.yaml"
    path.write_text(_spec_text(fixtures_dir, **changes))
    return path


def test_register_warns_and_stores_the_spec_as_written(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    text = f"Call it with {KEY} please"
    path = _spec_file(tmp_path, fixtures_dir, description=text)
    result = runner.invoke(app, ["register", str(path)])
    assert result.exit_code == 0, result.output
    assert f"description ({KIND})" in result.stderr
    assert "the registry and every export of the asset" in result.stderr
    assert KEY not in result.stdout + result.stderr
    spec = validate_spec(path)
    stored = get_asset(spec.name, spec.version)
    assert json.loads(stored["spec_json"])["description"] == text


def test_register_is_silent_for_a_clean_spec(tmp_path: Path, fixtures_dir: Path) -> None:
    path = _spec_file(
        tmp_path,
        fixtures_dir,
        description="Reads its key from OPENAI_API_KEY; see the vault",
        tags={"sha256": "9f86d081" * 8, "commit": "2fd4e1c6" * 5, "token_limit": "4096"},
        extensions={"com.example.auth": {"api_key": "${MODEL_KEY}"}},
    )
    result = runner.invoke(app, ["register", str(path)])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""


def test_a_refused_registration_does_not_say_the_text_was_stored(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    path = str(_spec_file(tmp_path, fixtures_dir, description=KEY))
    assert runner.invoke(app, ["register", path]).exit_code == 0
    again = runner.invoke(app, ["register", path])
    assert again.exit_code == 1
    assert "credential" not in again.stderr


def test_nested_fields_are_named_and_a_matching_key_is_not_printed() -> None:
    message = credential_warning(
        {"tags": {"owner": KEY, KEY: "x"}, "spec": {"tools": ["ok", KEY]}}, kept_in="it"
    )
    assert message is not None
    assert f"tags.owner ({KIND})" in message
    assert f"spec.tools[1] ({KIND})" in message
    assert KEY not in message
    assert "(a key that is itself a match)" in message


def test_a_rule_that_needs_the_field_name_matches() -> None:
    value = "wJalrXUtnFEMI/K7MDENG/" + "bPxRfiCYzzQ9mT4vLp"
    message = credential_warning({"tags": {"aws_secret_access_key": value}}, kept_in="it")
    assert message is not None and "tags.aws_secret_access_key (" in message
    assert value not in message


def test_a_hex_value_is_a_digest_only_where_the_field_says_so() -> None:
    value = "9f86d081" * 8
    assert credential_warning({"tags": {"checksum": value}}, kept_in="it") is None
    assert credential_warning({"tags": {"db_password": value}}, kept_in="it") is not None


def test_the_python_path_logs_the_warning(
    tmp_path: Path, fixtures_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = _spec_file(tmp_path, fixtures_dir, tags={"note": KEY})
    with caplog.at_level(logging.WARNING, logger="novafabric.capture.key_notice"):
        register_asset(validate_spec(path), path)
    assert f"tags.note ({KIND})" in caplog.text
    assert KEY not in caplog.text


@pytest.mark.parametrize("route", ["/api/assets", "/api/assets/register-from-yaml"])
def test_the_dashboard_routes_return_the_warning(
    tmp_path: Path, fixtures_dir: Path, route: str
) -> None:
    store = tmp_path / "runs"
    store.mkdir()
    client = TestClient(create_app(token=TOKEN, capsule_dir=store, db_path=tmp_path / "r.db"))
    bodies = []
    for changes in ({"description": KEY}, {"version": "2.0.0"}):
        body = {"spec_yaml": _spec_text(fixtures_dir, **changes), "confirmed": True}
        response = client.post(route, headers=HEADERS, json=body)
        assert response.status_code == 200, response.text
        assert KEY not in response.text
        assert response.json()["ok"] is True, response.text
        bodies.append(response.json())
    (warning,) = bodies[0]["warnings"]
    assert f"description ({KIND})" in warning
    assert "warnings" not in bodies[1]


def test_a_hold_reason_warns() -> None:
    result = runner.invoke(app, ["hold", "create", "reg", "--reason", f"case {KEY}"])
    assert result.exit_code == 0, result.output
    assert f"reason ({KIND})" in result.stderr
    assert "the hold ledger and the audit log" in result.stderr
    assert KEY not in result.output


def test_an_approval_note_warns(tmp_path: Path, fixtures_dir: Path) -> None:
    from novafabric.registry.store import get_connection

    path = _spec_file(tmp_path, fixtures_dir)
    asset = register_asset(validate_spec(path), path)
    conn = get_connection()
    conn.execute("UPDATE assets SET status = 'pending_approval'")
    conn.commit()
    conn.close()
    ref = f"{asset['name']}@{asset['version']}"
    result = runner.invoke(app, ["approve", ref, "--approver", "a", "--note", KEY])
    assert result.exit_code == 0, result.output
    assert f"note ({KIND})" in result.stderr
    assert KEY not in result.output


def test_the_dashboard_approve_route_returns_the_warning(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    from novafabric.registry.store import get_connection

    db = tmp_path / "r.db"
    path = _spec_file(tmp_path, fixtures_dir)
    asset = register_asset(validate_spec(path), path, db_path=db)
    conn = get_connection(db)
    conn.execute("UPDATE assets SET status = 'pending_approval'")
    conn.commit()
    conn.close()
    client = TestClient(create_app(token=TOKEN, capsule_dir=tmp_path, db_path=db))
    response = client.post(
        f"/api/assets/{asset['id']}/approve",
        headers=HEADERS,
        json={"role": "reviewer", "actor": "a", "note": KEY, "confirmed": True},
    )
    assert response.status_code == 200, response.text
    assert f"note ({KIND})" in response.json()["warnings"][0]
    assert KEY not in response.text


def test_annotation_text_warns_and_json_stays_on_stdout(tmp_path: Path) -> None:
    config = ["eval", "score", "config", "add", "--name", "ok", "--value-type", "boolean",
              "--description", "Is it ok?"]
    assert runner.invoke(app, config).exit_code == 0
    queue = runner.invoke(
        app,
        ["annotate", "queue", "create", "--name", "q", "--criteria", "ok",
         "--description", KEY, "--json"],
    )
    assert queue.exit_code == 0, queue.output
    assert json.loads(queue.stdout)["name"] == "q"
    assert f"description ({KIND})" in queue.stderr
    assert KEY not in queue.stderr

    capsules = [tmp_path / "one", tmp_path / "two"]
    items = []
    for number, capsule in enumerate(capsules):
        capsule.mkdir()
        (capsule / "capsule.yaml").write_text(f"run_id: 01HXAY7M5JZ8R7K4P9DPBYK2W{number}\n")
        added = runner.invoke(
            app, ["annotate", "queue", "add", "q", "--capsule", str(capsule), "--json"]
        )
        assert added.exit_code == 0, added.output
        items.append(json.loads(added.stdout)["item_id"])
    claimed = runner.invoke(app, ["annotate", "next", "--queue", "q", "--as", "reviewer:a"])
    assert claimed.exit_code == 0, claimed.output
    submitted = runner.invoke(
        app,
        ["annotate", "submit", items[0], "--score", "ok=true", "--as", "reviewer:a",
         "--note", KEY],
    )
    skipped = runner.invoke(app, ["annotate", "skip", items[1], "--note", KEY])
    for result in (submitted, skipped):
        assert result.exit_code == 0, result.output
        assert f"note ({KIND})" in result.stderr
        assert KEY not in result.output


def test_a_prompt_template_warns_once_per_new_version() -> None:
    args = ["prompt", "register", "triage", "-t", f"Use {KEY}", "-m", "first"]
    first = runner.invoke(app, args)
    assert first.exit_code == 0, first.output
    assert f"template ({KIND})" in first.stderr
    assert KEY not in first.output
    assert "credential" not in runner.invoke(app, args).stderr
    clean = runner.invoke(app, ["prompt", "register", "other", "-t", "Sum up {text}"])
    assert clean.exit_code == 0, clean.output
    assert "credential" not in clean.stderr


def test_an_unsafe_skip_rationale_warns(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: 01HXAY7M5JZ8R7K4P9DPBYK2WX\n")
    (capsule / "trace.jsonl").write_text(json.dumps({"text": KEY}) + "\n")
    assert runner.invoke(app, ["redact", str(capsule)]).exit_code == 0
    proof = json.loads((capsule / "redaction-proof.json").read_text())
    finding = proof["findings"][0]["finding_id"]
    result = runner.invoke(
        app, ["redact", str(capsule), "--mark-unsafe-skip", finding, "--rationale", KEY]
    )
    assert result.exit_code == 0, result.output
    assert f"rationale ({KIND})" in result.stderr
    assert KEY not in result.output
