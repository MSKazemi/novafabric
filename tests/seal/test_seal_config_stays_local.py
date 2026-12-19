"""``--seal-config`` pins anchors for one command, and a refusal over a pin names it.

Left in ``os.environ`` it pinned one file's anchors on everything run later in the same
process, so a fresh, genuine capsule was refused as ``seal_failed``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from novafabric.cli.main import app
from novafabric.trust.novaseal.capsule_verify import SEAL_REASONS, capsule_seal_verdict
from novafabric.trust.novaseal.config import load_signing_profile

from ._x509_pki import make_pki
from .test_uncovered_evidence import (  # noqa: F401 — _isolated is an autouse fixture
    _captured,
    _isolated,
    _key,
    _seal,
    runner,
)


def _sealed(tmp_path: Path) -> Path:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)
    return capsule


def _config(tmp_path: Path, name: str, extra: str) -> Path:
    """The signer's own profile plus *extra* pin lines."""
    base = (tmp_path / "novaseal.yaml").read_text()
    kept = [line for line in base.splitlines() if not line.startswith("ca_bundle:")]
    path = tmp_path / name
    path.write_text("\n".join(kept) + "\n" + extra)
    return path


def _stranger_ca(tmp_path: Path) -> Path:
    pki = make_pki("stranger")
    path = tmp_path / "stranger-ca.pem"
    path.write_bytes(pki.root.cert_pem + pki.intermediate.cert_pem)
    return path


@pytest.mark.parametrize("previous", [None, "kept.yaml"])
def test_verify_leaves_the_seal_config_variable_as_it_found_it(
    previous: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _sealed(tmp_path)
    config = _config(tmp_path, "one.yaml", "")
    if previous is not None:
        monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", previous)

    result = runner.invoke(app, ["verify", str(capsule), "--seal-config", str(config)])

    assert result.exit_code == 0, result.output
    assert os.environ.get("NOVAFABRIC_SEAL_CONFIG") == previous


def test_a_pin_given_to_one_verify_does_not_refuse_the_next_export(tmp_path: Path) -> None:
    capsule = _sealed(tmp_path)
    pinned = _config(tmp_path, "pinned.yaml", f"ca_bundle: {_stranger_ca(tmp_path)}\n")
    assert runner.invoke(app, ["verify", str(capsule), "--seal-config", str(pinned)]).exit_code == 1

    result = runner.invoke(
        app,
        ["export-evidence", str(capsule), "--key", str(_key(tmp_path)),
         "-o", str(tmp_path / "bundle.zip")],
    )

    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    ("pin", "reason"),
    [("ca_bundle: {ca}\n", "signer_chain_invalid"),
     ("ca_bundle: {own}\ntsa_ca_certs:\n  - {ca}\n", "timestamp_untrusted")],
)
def test_a_refusal_over_a_pin_names_it(
    pin: str, reason: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _sealed(tmp_path)
    extra = pin.format(ca=_stranger_ca(tmp_path), own=tmp_path / "ca.pem")
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(_config(tmp_path, "p.yaml", extra)))

    verdict = capsule_seal_verdict(capsule, profile_loader=load_signing_profile)

    assert (verdict.coverage, verdict.reason) == ("invalid", reason), verdict.detail
    assert reason in SEAL_REASONS
