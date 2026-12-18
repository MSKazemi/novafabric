"""A seal that does not verify is said by every reader, and no axis or claim stays clean.

Over a broken or partial seal: the regulatory reports claim nothing from the capsule,
``scan-secrets`` says the seal fails and does not pass a gate, and the trust radar shows no
clean secret or redaction axis beside files nothing read.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.serve.app import create_app

from .test_every_export_checks_the_seal import _damage, _sealed
from .test_uncovered_evidence import (  # noqa: F401 — _isolated is an autouse fixture
    TOKEN,
    _captured,
    _isolated,
    _seal,
)

runner = CliRunner()
_WIDE = {"COLUMNS": "400"}


def _bad_signature(capsule: Path) -> None:
    """Change the signature only: every file still matches its sealed digest."""
    path = capsule / ".seal" / "manifest.dsse"
    envelope = json.loads(path.read_text())
    raw = bytearray(base64.b64decode(envelope["signatures"][0]["sig"]))
    raw[-3] ^= 0x01
    envelope["signatures"][0]["sig"] = base64.b64encode(bytes(raw)).decode()
    path.write_text(json.dumps(envelope))


def _euaiact_record(capsule: Path, tmp_path: Path) -> dict[str, Any]:
    out = tmp_path / "eu.json"
    result = runner.invoke(
        app, ["euaiact", "export", "--capsules-dir", str(capsule.parent), "-o", str(out)]
    )
    assert result.exit_code == 0, result.output
    [record] = json.loads(out.read_text())
    return record


@pytest.mark.parametrize("damage", ["signature", "broken-seal", "edited-file"])
def test_the_eu_log_claims_no_proof_or_manifest_over_a_broken_seal(
    damage: str, tmp_path: Path
) -> None:
    capsule = _sealed(tmp_path)
    _bad_signature(capsule) if damage == "signature" else _damage(capsule, damage)

    compliance = _euaiact_record(capsule, tmp_path)["euaiact_compliance"]

    for claim in ("secret_redaction_proof", "pii_redaction_manifest"):
        assert compliance[claim] in ("unverifiable", "not_covered_by_seal"), claim


def test_the_eu_log_over_a_sound_seal_still_says_present(tmp_path: Path) -> None:
    compliance = _euaiact_record(_sealed(tmp_path), tmp_path)["euaiact_compliance"]

    assert compliance["secret_redaction_proof"] == "present"


@pytest.mark.parametrize("damaged", [False, True])
def test_annex_iv_operator_text_quotes_nothing_from_a_capsule_whose_seal_fails(
    damaged: bool, tmp_path: Path
) -> None:
    capsule = _sealed(tmp_path)
    if damaged:
        _bad_signature(capsule)
    out = tmp_path / "annex"

    result = runner.invoke(
        app, ["export-annex-iv", str(capsule), "--output-dir", str(out), "--deployment-id", "d1"]
    )

    assert result.exit_code == 0, result.output
    [path] = out.glob("*.jsonld")
    elements = {e["element_id"]: e for e in json.loads(path.read_text())["elements"]}
    assert {elements[i]["evidence_source"] for i in (5, 10)} == {"operator_asserted"}
    assert ("redaction-proof.json" in elements[5]["content"]) is not damaged
    assert ("<redaction_proof_ref:unverifiable>" in elements[5]["content"]) is damaged
    assert ("<command:unverifiable>" in elements[10]["content"]) is damaged


@pytest.mark.parametrize("fail_on", [None, "critical"])
def test_scan_secrets_says_the_seal_does_not_verify(fail_on: str | None, tmp_path: Path) -> None:
    capsule = _sealed(tmp_path)
    _bad_signature(capsule)
    argv = ["scan-secrets", str(capsule)] + (["--fail-on", fail_on] if fail_on else [])

    result = runner.invoke(app, argv, env=_WIDE)

    assert "does not verify" in result.output and "signature_invalid" in result.output
    assert result.exit_code == (1 if fail_on else 0), result.output


def test_scan_secrets_json_carries_the_seal_status(tmp_path: Path) -> None:
    capsule = _sealed(tmp_path)
    _bad_signature(capsule)

    result = runner.invoke(app, ["scan-secrets", str(capsule), "--json"])

    shown = json.loads(result.stdout)
    assert (shown["seal_status"], shown["seal_reason"]) == ("invalid", "signature_invalid")


def test_scan_secrets_is_quiet_about_a_sound_seal(tmp_path: Path) -> None:
    capsule = _sealed(tmp_path)

    result = runner.invoke(app, ["scan-secrets", str(capsule), "--fail-on", "critical"], env=_WIDE)

    assert result.exit_code == 0, result.output
    assert "does not verify" not in result.output


def test_the_scan_route_does_not_pass_a_gate_over_a_failed_seal(tmp_path: Path) -> None:
    capsule = _sealed(tmp_path)
    _bad_signature(capsule)
    client = TestClient(
        create_app(token=TOKEN, capsule_dir=capsule.parent, db_path=tmp_path / "r.db")
    )

    answer = client.get(
        f"/api/runs/{capsule.name}/scan-secrets?fail_on=critical",
        headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"},
    ).json()

    assert answer["seal_status"] == "invalid"
    assert answer["triggered"] is True


def test_the_radar_shows_no_clean_scan_beside_an_uncovered_file(tmp_path: Path) -> None:
    capsule = _sealed(tmp_path)
    (capsule / "outputs" / "added.txt").write_text("key AKIAIOSFODNN7EXAMPLE\n")

    result = runner.invoke(app, ["trust-radar", "--capsule", str(capsule), "--json"])

    radar = json.loads(result.stdout)
    states = {axis["key"]: axis["state"] for axis in radar["axes"]}
    assert states["signature"] == "ok"
    assert "ok" not in (states["secret_scan"], states["redaction_coverage"])


def test_a_proof_added_after_sealing_that_the_manifest_names_fails_the_seal(
    tmp_path: Path,
) -> None:
    """Not ``not_covered``: the signed manifest names the proof, so ``nova verify`` fails too."""
    capsule = _sealed_without_the_proof(tmp_path)

    verify = runner.invoke(app, ["verify", str(capsule)], env=_WIDE)
    record = _euaiact_record(capsule, tmp_path)

    assert verify.exit_code != 0, verify.output
    assert "added after sealing" in verify.output
    assert record["seal_status"] == "invalid"


def _sealed_without_the_proof(tmp_path: Path) -> Path:
    capsule = _captured(tmp_path)
    proof = capsule / "redaction-proof.json"
    content = proof.read_bytes()
    proof.unlink()
    _seal(capsule, tmp_path)
    proof.write_bytes(content)
    return capsule
