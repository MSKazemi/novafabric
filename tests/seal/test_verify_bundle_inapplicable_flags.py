"""A trust flag ``nova verify <bundle.zip>`` cannot honour is a usage error, never a PASS.

The ZIP path checks no signer chain, and it uses CRLs only for the RFC 3161 token's TSA
chain. Dropping ``--ca-bundle`` or a CRL flag without ``--tsa-ca-bundle`` and printing
PASSED told the operator that a check they asked for had passed.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

from .test_verify_evidence_bundle import _make_bundle

runner = CliRunner()


@pytest.mark.parametrize(
    "flags",
    [
        pytest.param(["--ca-bundle", "ca.pem"], id="ca-bundle"),
        pytest.param(["--crl-dir", "crl"], id="crl-dir"),
        pytest.param(["--crl-strict"], id="crl-strict"),
        pytest.param(["--seal-config", "novaseal.yaml"], id="seal-config"),
        pytest.param(["--backend", "sigstore"], id="backend-sigstore"),
        pytest.param(["--backend", "bogus"], id="backend-bogus"),
    ],
)
def test_a_flag_the_bundle_check_cannot_honour_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "ca.pem").write_text("x")
    (tmp_path / "crl").mkdir()
    bundle = _make_bundle(tmp_path / "b.zip", {"run-capsule/capsule.yaml": b"run_id: r1\n"})

    result = runner.invoke(app, ["verify", *flags, str(bundle)])

    assert result.exit_code == 2, result.output
    assert "PASSED" not in result.output
    assert flags[0] in result.output


def test_the_same_bundle_passes_without_the_flags(tmp_path: Path) -> None:
    bundle = _make_bundle(tmp_path / "b.zip", {"run-capsule/capsule.yaml": b"run_id: r1\n"})

    result = runner.invoke(app, ["verify", str(bundle)])

    assert result.exit_code == 0, result.output
    assert "PASSED" in result.output


@pytest.mark.parametrize("flags", [[], ["--json"], ["--backend", "local"]])
def test_an_inherited_seal_config_does_not_refuse_a_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    # NOVAFABRIC_SEAL_CONFIG is how a host is configured for capsules, not a request
    # about this bundle.
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(tmp_path / "novaseal.yaml"))
    bundle = _make_bundle(tmp_path / "b.zip", {"run-capsule/capsule.yaml": b"run_id: r1\n"})

    result = runner.invoke(app, ["verify", *flags, str(bundle)])

    assert result.exit_code == 0, result.output
