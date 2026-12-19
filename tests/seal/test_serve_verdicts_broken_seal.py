"""A serve read that judges a capsule says when its seal does not verify.

The answer carries ``seal_status`` and ``seal_reason``, and a verdict in it does not
read as OK. A sound or never-sealed capsule is answered as before, without them.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.completeness import compute_completeness
from novafabric.serve.app import create_app

from ._x509_pki import make_pki
from .test_replay_capsule_verifies_when_sealed import _isolated  # noqa: F401
from .test_uncovered_evidence import _captured, _seal

runner = CliRunner()
TOKEN = "test-token-1234567890abcdef"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BROKEN = ("invalid", "digest_mismatch")


ASSET = {"asset": {"domain": "employment", "description": "ranks job applicants"}}


@pytest.fixture
def extra() -> dict[str, Any]:
    """Manifest entries added before sealing."""
    return {}


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: dict[str, Any]) -> Path:
    """A captured capsule, sealed, with its signer's CA pinned by the profile."""
    made = _captured(tmp_path)
    manifest = yaml.safe_load((made / "capsule.yaml").read_text())
    manifest.update(extra)
    (made / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    # A completeness assertion, so a safety case has a claim it can support.
    (made / "completeness.json").write_text(
        compute_completeness(made, made.name).model_dump_json()
    )
    _seal(made, tmp_path)
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(tmp_path / "novaseal.yaml"))
    return made


def edit_status(capsule: Path) -> None:
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest["status"] = "aborted"
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))


def edit_output(capsule: Path) -> None:
    (capsule / "outputs" / "stdout.txt").write_text("something else\n")


def change_pin(capsule: Path) -> None:
    """The profile now pins another CA than the one that issued the signer."""
    other = make_pki("other")
    bundle = capsule.parent.parent / "ca.pem"
    bundle.write_bytes(other.root.cert_pem + other.intermediate.cert_pem)


TAMPERS = [edit_status, edit_output, change_pin]


@pytest.fixture
def client(capsule: Path, tmp_path: Path) -> Iterator[TestClient]:
    server = create_app(token=TOKEN, capsule_dir=capsule.parent, db_path=tmp_path / "registry.db")
    with TestClient(server, base_url="http://localhost") as made:
        yield made


def answer(client: TestClient, method: str, url: str) -> dict[str, Any]:
    response = client.request(method, url, headers=AUTH)
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


def assert_flagged(body: dict[str, Any]) -> None:
    assert body["seal_status"] in BROKEN, body
    assert body["seal_reason"]


def backing_states(case: dict[str, Any]) -> set[str]:
    return {n["backing_state"] for n in case["nodes"] if n["node_type"] == "claim"}


@pytest.mark.parametrize("tamper", TAMPERS)
def test_validate_is_not_valid(client: TestClient, capsule: Path, tamper: Any) -> None:
    tamper(capsule)

    body = answer(client, "POST", f"/api/runs/{capsule.name}/validate")

    assert_flagged(body)
    assert body["valid"] is False
    assert any("seal does not verify" in e for e in body["errors"])


@pytest.mark.parametrize("extra", [ASSET])
@pytest.mark.parametrize("tamper", TAMPERS)
def test_classify_says_the_asset_cannot_be_trusted(
    client: TestClient, capsule: Path, tamper: Any
) -> None:
    tamper(capsule)

    body = answer(client, "GET", f"/api/governance/classify?run_id={capsule.name}")

    assert_flagged(body)
    assert body["note"].startswith("The capsule's seal does not verify")


@pytest.mark.parametrize("tamper", TAMPERS)
def test_safety_case_supports_no_claim(client: TestClient, capsule: Path, tamper: Any) -> None:
    tamper(capsule)

    body = answer(client, "GET", f"/api/runs/{capsule.name}/safety-case")

    assert_flagged(body)
    assert "SUPPORTED" not in backing_states(body)


@pytest.mark.parametrize("tamper", TAMPERS)
def test_the_cli_safety_case_supports_no_claim(
    capsule: Path, tmp_path: Path, tamper: Any
) -> None:
    tamper(capsule)
    out = tmp_path / "case.json"

    result = runner.invoke(app, ["safety-case", "build", str(capsule), "--output", str(out)])

    assert out.is_file(), result.output
    assert "SUPPORTED" not in backing_states(json.loads(out.read_text()))


def test_a_sound_capsule_is_answered_without_a_flag(client: TestClient, capsule: Path) -> None:
    validate = answer(client, "POST", f"/api/runs/{capsule.name}/validate")
    case = answer(client, "GET", f"/api/runs/{capsule.name}/safety-case")

    for body in (validate, case):
        assert "seal_status" not in body and "seal_reason" not in body
    assert validate["valid"] is True, validate
    assert "SUPPORTED" in backing_states(case)


@pytest.mark.parametrize("extra", [ASSET])
def test_a_sound_capsule_is_classified_without_a_flag(client: TestClient, capsule: Path) -> None:
    body = answer(client, "GET", f"/api/governance/classify?run_id={capsule.name}")

    assert "seal_status" not in body and "seal_reason" not in body
    assert body["note"].startswith("Classified from")
