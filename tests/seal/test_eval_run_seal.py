"""An eval run over a capsule whose seal does not verify is not a pass.

``nova eval run`` and ``POST /api/eval/run`` share the rule: the finding names the
broken seal and the verdict is FAIL, whatever the suite's metrics say.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.serve.app import create_app

from ._x509_pki import make_pki
from .test_replay_capsule_verifies_when_sealed import _capture, _isolated, sealing  # noqa: F401

runner = CliRunner()
SUITE = "novafabric-smoke-v1"
TOKEN = "test-token-1234567890abcdef"


def _edit_output(capsule: Path) -> None:
    (capsule / "outputs" / "stdout.txt").write_text("something else\n")


def _edit_status(capsule: Path) -> None:
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest["status"] = "failed"
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))


def _api(tmp_path: Path, capsule: Path) -> dict[str, Any]:
    server = create_app(token=TOKEN, capsule_dir=capsule.parent, db_path=tmp_path / "registry.db")
    with TestClient(server, base_url="http://localhost") as client:
        response = client.post(
            "/api/eval/run",
            json={"run_id": capsule.name, "suite": SUITE},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    assert response.status_code == 200, response.text
    return response.json()


def _cli(tmp_path: Path, capsule: Path) -> tuple[Any, dict[str, Any]]:
    out = tmp_path / "result.json"
    result = runner.invoke(
        app, ["eval", "run", str(capsule), "--suite", SUITE, "--output", str(out)]
    )
    return result, json.loads(out.read_text())


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("tamper", [_edit_output, _edit_status])
def test_api_does_not_pass_a_capsule_whose_seal_is_broken(tmp_path: Path, tamper: Any) -> None:
    capsule = _capture(tmp_path)
    tamper(capsule)

    body = _api(tmp_path, capsule)

    assert body["result"]["passed"] is False
    (finding,) = body["findings"]
    assert (finding["check"], finding["reason"]) == ("capsule_seal", "evidence_modified")
    assert "seal does not verify" in finding["message"]
    assert finding["message"] in body["result"]["notes"]


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("tamper", [_edit_output, _edit_status])
def test_cli_does_not_pass_a_capsule_whose_seal_is_broken(tmp_path: Path, tamper: Any) -> None:
    capsule = _capture(tmp_path)
    tamper(capsule)

    result, record = _cli(tmp_path, capsule)

    assert result.exit_code == 1, result.output
    assert "seal does not verify (reason: evidence_modified)" in " ".join(result.output.split())
    assert record["passed"] is False
    assert "seal does not verify" in record["notes"]


@pytest.mark.usefixtures("sealing")
def test_a_seal_that_is_not_a_directory_is_broken_too(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    (capsule / ".seal").rename(tmp_path / "moved-seal")
    (capsule / ".seal").write_text("not a seal")

    body = _api(tmp_path, capsule)
    result, record = _cli(tmp_path, capsule)

    assert body["result"]["passed"] is False
    assert body["findings"][0]["reason"] == "seal_not_a_directory"
    assert (result.exit_code, record["passed"]) == (1, False)


@pytest.mark.usefixtures("sealing")
def test_an_intact_sealed_capsule_passes_without_findings(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)

    body = _api(tmp_path, capsule)
    result, record = _cli(tmp_path, capsule)

    assert (body["result"]["passed"], body["findings"]) == (True, [])
    assert (result.exit_code, record["passed"], record["notes"]) == (0, True, None)


def test_an_unsealed_capsule_is_evaluated_as_before(tmp_path: Path) -> None:
    from .test_uncovered_evidence import _captured

    capsule = _captured(tmp_path)

    body = _api(tmp_path, capsule)
    result, record = _cli(tmp_path, capsule)

    assert (body["result"]["passed"], body["findings"]) == (True, [])
    assert (result.exit_code, record["passed"]) == (0, True)


@pytest.mark.usefixtures("sealing")
def test_a_signer_outside_the_pinned_ca_is_not_passed(tmp_path: Path) -> None:
    """The profile's CA pin applies, as for ``nova verify``."""
    capsule = _capture(tmp_path)
    other = make_pki("other")
    (tmp_path / "ca.pem").write_bytes(other.root.cert_pem + other.intermediate.cert_pem)
    assert runner.invoke(app, ["verify", str(capsule)]).exit_code != 0

    body = _api(tmp_path, capsule)
    result, record = _cli(tmp_path, capsule)

    assert body["result"]["passed"] is False
    assert body["findings"][0]["reason"] == "signer_chain_invalid"
    assert (result.exit_code, record["passed"]) == (1, False)
