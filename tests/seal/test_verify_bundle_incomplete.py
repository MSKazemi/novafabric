"""An Evidence Bundle of a capture that stopped part way does not pass ``nova verify``.

``nova verify <capsule-dir>`` exits 1 for a manifest that still carries
``metadata.capture_incomplete``, sealed or not. The bundle verifier answers the
same for a capsule copy it carries. Exporting such a capsule, and re-signing its
bundle, judge the files alone and still work.
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.finalize import evidence_digests
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.evidence.bundle import (
    CapsuleSetBundleBuilder,
    EvidenceBundleBuilder,
    reseal_bundle_members,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.serve.evidence_verify import verify_bundle_file
from novafabric.trust.novaseal import KeyConfig, NovaSeal
from seal.test_verify_evidence_bundle import _files, _make_bundle

from ._x509_pki import make_pki

runner = CliRunner()

_MARKER = {"capture_incomplete": "stopped before the final manifest"}


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No real seal config or log is read."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("HOME", str(home))


def _sealed_capture(
    tmp_path: Path, name: str, marker: dict[str, str], *, code: str = "pass"
) -> Path:
    """A real capture of *code*, given *marker* and then sealed."""
    capsule = (
        CaptureOrchestrator(base_dir=tmp_path / f"runs-{name}")
        .run(command=[sys.executable, "-c", code])
        .capsule_dir
    )
    path = capsule / "capsule.yaml"
    manifest: dict[str, Any] = yaml.safe_load(path.read_text())
    manifest["metadata"] = {**(manifest.get("metadata") or {}), **marker}
    manifest["evidence_digests"] = evidence_digests(capsule)
    path.write_text(yaml.safe_dump(manifest))
    pki = make_pki(f"bundle-incomplete-{name}")
    (tmp_path / f"{name}.key").write_bytes(pki.leaf.key_pem)
    (tmp_path / f"{name}.crt").write_bytes(pki.leaf.cert_pem)
    config = KeyConfig(
        profile="local",
        key_path=str(tmp_path / f"{name}.key"),
        cert_path=str(tmp_path / f"{name}.crt"),
    )
    with NovaSeal(config=config, tsa_url="", db_path=str(tmp_path / f"{name}.db")) as sealer:
        sealed = sealer.seal(manifest)
    seal_dir = capsule / ".seal"
    seal_dir.mkdir()
    (seal_dir / "manifest.dsse").write_bytes(sealed.dsse_envelope)
    (seal_dir / "manifest.dsse.tsr").write_bytes(sealed.tsr)
    (seal_dir / "log-entry.json").write_text(json.dumps(sealed.log_entry))
    return capsule


def _signer(tmp_path: Path) -> LocalSigner:
    """One key per test: re-signing needs the key the bundle was built with."""
    priv = tmp_path / "bundle-keys" / "ed25519.pem"
    if not priv.exists():
        generate_keypair(priv.parent)
    return LocalSigner(priv)


def _bundle(tmp_path: Path, marker: dict[str, str]) -> Path:
    out = tmp_path / "evidence.zip"
    EvidenceBundleBuilder(
        _sealed_capture(tmp_path, "a", marker), _signer(tmp_path), out, require_seal=True
    ).build()
    return out


def _verify(bundle: Path, *extra: str) -> tuple[int, str]:
    result = runner.invoke(app, ["verify", str(bundle), *extra])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return result.exit_code, result.output


def test_the_text_report_says_the_capture_is_incomplete_and_fails(tmp_path: Path) -> None:
    code, output = _verify(_bundle(tmp_path, _MARKER))

    flat = " ".join(output.split())
    assert code == 1, output
    assert "incomplete capsule" in flat
    assert "metadata.capture_incomplete" in flat
    assert "Evidence Bundle verification FAILED" in flat


def test_the_json_report_says_the_capture_is_incomplete_and_fails(tmp_path: Path) -> None:
    code, output = _verify(_bundle(tmp_path, _MARKER), "--json")

    payload = json.loads(output)
    assert code == 1, output
    assert (payload["valid"], payload["capture_incomplete"]) == (False, True)
    assert any(
        e.startswith("run-capsule/: incomplete capsule") for e in payload["errors"]
    ), payload
    # The files and signatures are sound, and the report still says so.
    assert (payload["artifacts_ok"], payload["bad_subjects"], payload["members_signed"]) == (
        True,
        [],
        True,
    )


def test_a_finished_sealed_capture_is_unchanged(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path, {})

    code, output = _verify(bundle)
    assert code == 0, output
    assert "incomplete capsule" not in output
    assert "Capture finished" not in output

    code, output = _verify(bundle, "--json")
    assert code == 0, output
    assert {"capture_incomplete", "errors"}.isdisjoint(json.loads(output))


def test_a_capsule_set_names_the_member_that_stopped(tmp_path: Path) -> None:
    done = _sealed_capture(tmp_path, "done", {})
    stopped = _sealed_capture(tmp_path, "stopped", _MARKER)
    run_id = yaml.safe_load((stopped / "capsule.yaml").read_text())["run_id"]
    out = tmp_path / "set.zip"
    CapsuleSetBundleBuilder([done, stopped], _signer(tmp_path), out).build()

    code, output = _verify(out, "--json")

    assert code == 1, output
    errors = json.loads(output)["errors"]
    assert [e.split(": ", 1)[0] for e in errors] == [f"run-capsule/{run_id}/"]


def test_an_unsealed_incomplete_copy_fails_too(tmp_path: Path) -> None:
    files = _files()
    files["run-capsule/capsule.yaml"] = yaml.safe_dump(
        {"run_id": "r1", "metadata": _MARKER}
    ).encode()

    code, output = _verify(_make_bundle(tmp_path / "ev.zip", files), "--json")

    assert code == 1, output
    assert json.loads(output)["capture_incomplete"] is True


def test_the_signed_marker_is_reported_when_the_copy_dropped_it(tmp_path: Path) -> None:
    files = _files()
    signed = json.dumps({"run_id": "r1", "metadata": _MARKER}).encode()
    files["run-capsule/.seal/manifest.dsse"] = json.dumps(
        {"payload": base64.b64encode(signed).decode(), "signatures": []}
    ).encode()

    code, output = _verify(_make_bundle(tmp_path / "ev.zip", files), "--json")

    assert code == 1, output
    assert json.loads(output)["capture_incomplete"] is True


def test_the_server_route_reaches_the_same_verdict(tmp_path: Path) -> None:
    _bundle(tmp_path, _MARKER)

    check = verify_bundle_file(
        tmp_path, "evidence", trusted_public_pems=[], tsa_chain_check=lambda _token, _digest: None
    )

    assert check.ok is False
    assert any("incomplete capsule" in p for p in check.outcome.problems())
    # The integrity of what was packaged is a separate question, and it holds.
    assert check.outcome.signed_content_ok is True


def test_the_bundle_can_still_be_re_signed(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path, _MARKER)

    reseal_bundle_members(bundle, _signer(tmp_path))

    assert _verify(bundle)[0] == 1
