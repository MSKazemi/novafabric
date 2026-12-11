"""The evidence inventory's ``verified`` column runs the real bundle verifier (review serve-17).

``report_evidence_inventory`` recomputed ``manifest_hash`` its own way — a different
canonicalisation from the one bundles are built with — so every valid bundle showed
``verified: False``. It now asks :func:`verify_bundle_archive`, the recipe ``nova
verify <bundle>.zip`` and ``POST /api/evidence/{id}/verify`` use.
"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.evidence.signing import generate_keypair
from novafabric.serve.reports import report_evidence_inventory


@pytest.fixture()
def bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(evidence))
    cap = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        command=[sys.executable, "-c", "pass"]
    ).capsule_dir
    keys = tmp_path / "keys"
    keys.mkdir()
    key, _ = generate_keypair(keys)
    out = evidence / f"{cap.name}.zip"
    result = CliRunner().invoke(app, ["export-evidence", str(cap), "--key", str(key), "--output", str(out)])
    assert result.exit_code == 0, result.output
    return out


def test_a_valid_bundle_is_verified(bundle: Path) -> None:
    _, rows = report_evidence_inventory()
    (row,) = rows
    assert row["verified"] is True


def test_a_tampered_bundle_is_not(bundle: Path, tmp_path: Path) -> None:
    tampered = tmp_path / "t.zip"
    with zipfile.ZipFile(bundle) as src, zipfile.ZipFile(tampered, "w") as dst:
        victim = next(
            i.filename for i in src.infolist() if i.filename != "manifest.json" and not i.is_dir()
        )
        for info in src.infolist():
            data = src.read(info)
            dst.writestr(info, data + b"\n" if info.filename == victim else data)
    tampered.replace(bundle)
    _, rows = report_evidence_inventory()
    (row,) = rows
    assert row["verified"] is False


# --- The inventory honours the operator's trust list, like GET /api/evidence -------------
#
# The report ran verify_bundle_archive with no anchors, so with
# NOVAFABRIC_EVIDENCE_TRUSTED_KEYS set a bundle signed by a key outside the list still
# read verified: True here while /api/evidence said False for the same file.


def test_a_bundle_signed_outside_the_trust_list_is_not_verified(
    bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other-keys"
    other.mkdir()
    _, other_pub = generate_keypair(other)
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_TRUSTED_KEYS", str(other_pub))
    cols, rows = report_evidence_inventory()
    (row,) = rows
    assert row["verified"] is False
    assert "signer_trust" in cols


def test_a_bundle_signed_by_a_trusted_key_is_verified_and_anchored(
    bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_TRUSTED_KEYS", str(tmp_path / "keys" / "ed25519.pub.pem"))
    _, rows = report_evidence_inventory()
    (row,) = rows
    assert row["verified"] is True
    assert row["signer_trust"] == "anchored"


def test_without_a_trust_list_the_signer_is_reported_unanchored(bundle: Path) -> None:
    _, rows = report_evidence_inventory()
    (row,) = rows
    assert row["verified"] is True
    assert row["signer_trust"] == "unanchored"


def test_an_unusable_trust_list_verifies_nothing(
    bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_TRUSTED_KEYS", str(tmp_path / "missing.pem"))
    _, rows = report_evidence_inventory()
    (row,) = rows
    assert row["verified"] is False


def test_a_linked_bundle_is_not_listed(bundle: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.zip"
    bundle.replace(outside)
    bundle.symlink_to(outside)
    _, rows = report_evidence_inventory()
    assert rows == []
