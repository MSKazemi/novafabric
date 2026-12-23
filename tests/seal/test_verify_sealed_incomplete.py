"""A sealed capsule marked ``capture_incomplete`` does not pass ``nova verify``.

The seal can be sound while the evidence under it stopped part way: the signature
covers whatever was on disk when it was sealed. ``nova verify`` documents exit 1 for
a manifest that still carries the marker, sealed or not. The export guard judges the
seal alone, so its verdict does not change.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.finalize import evidence_digests
from novafabric.cli.main import app
from novafabric.compliance.export._seal_guard import seal_is_valid_or_refuse
from novafabric.trust.capsule_flags import flags_from_capsule
from novafabric.trust.novaseal import KeyConfig, NovaSeal
from novafabric.trust.novaseal.capsule_verify import capsule_seal_verifies, verify_capsule

from ._x509_pki import make_pki

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No real seal config or log is read."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("HOME", str(home))


def _sealed(tmp_path: Path, metadata: dict[str, str]) -> Path:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "model-calls.jsonl").write_text('{"model": "m"}\n')
    manifest: dict[str, Any] = {
        "run_id": "run-incomplete",
        "status": "success",
        "metadata": metadata,
        "evidence_digests": evidence_digests(capsule),
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    pki = make_pki("sealed-incomplete")
    (tmp_path / "k.pem").write_bytes(pki.leaf.key_pem)
    (tmp_path / "c.pem").write_bytes(pki.leaf.cert_pem)
    config = KeyConfig(
        profile="local", key_path=str(tmp_path / "k.pem"), cert_path=str(tmp_path / "c.pem")
    )
    with NovaSeal(config=config, tsa_url="", db_path=str(tmp_path / "log.db")) as sealer:
        bundle = sealer.seal(manifest)
    seal_dir = capsule / ".seal"
    seal_dir.mkdir()
    (seal_dir / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (seal_dir / "manifest.dsse.tsr").write_bytes(bundle.tsr)
    (seal_dir / "log-entry.json").write_text(json.dumps(bundle.log_entry))
    return capsule


def _marked(tmp_path: Path) -> Path:
    return _sealed(tmp_path, {"capture_incomplete": "stopped before the final manifest"})


def _verify(capsule: Path, *extra: str) -> tuple[int, str]:
    result = runner.invoke(app, ["verify", str(capsule), *extra])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return result.exit_code, result.output


def test_the_text_report_says_the_capture_is_incomplete_and_fails(tmp_path: Path) -> None:
    code, output = _verify(_marked(tmp_path))

    flat = " ".join(output.split())
    assert code == 1, output
    assert "incomplete capsule" in flat
    assert "metadata.capture_incomplete" in flat


def test_the_json_report_says_the_capture_is_incomplete_and_fails(tmp_path: Path) -> None:
    code, output = _verify(_marked(tmp_path), "--json")

    payload = json.loads(output)
    assert code == 1
    assert (payload["valid"], payload["capture_incomplete"], payload["sealed"]) == (
        False,
        True,
        True,
    )
    # The seal itself is sound, and the report still says so.
    assert (payload["signature_ok"], payload["capsule_binding_ok"]) == (True, True)
    assert any("incomplete capsule" in error for error in payload["errors"])


def test_a_finished_sealed_capture_is_unchanged(tmp_path: Path) -> None:
    capsule = _sealed(tmp_path, {})

    code, output = _verify(capsule)
    assert code == 0, output
    assert "incomplete capsule" not in output
    assert "Capture finished" not in output

    code, output = _verify(capsule, "--json")
    assert code == 0, output
    assert "capture_incomplete" not in json.loads(output)


def test_the_signed_marker_is_reported_when_the_file_dropped_it(tmp_path: Path) -> None:
    capsule = _marked(tmp_path)
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest["metadata"] = {}
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))

    code, output = _verify(capsule, "--json")

    assert code == 1
    assert json.loads(output)["capture_incomplete"] is True


def test_no_surface_calls_it_valid_when_nova_verify_does_not(tmp_path: Path) -> None:
    capsule = _marked(tmp_path)

    report = verify_capsule(capsule)
    flags = flags_from_capsule(capsule)

    assert (report.capture_incomplete, report.valid) == (True, False)
    assert (flags["valid"], flags["signature_ok"]) == (False, False)


def test_the_export_guard_still_judges_the_seal_alone(tmp_path: Path) -> None:
    capsule = _marked(tmp_path)

    assert seal_is_valid_or_refuse(capsule) is True
    assert capsule_seal_verifies(capsule) is True
