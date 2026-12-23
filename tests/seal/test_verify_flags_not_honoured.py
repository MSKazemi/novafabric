"""``nova verify`` refuses a flag the path it takes cannot honour.

Each path (Evidence Bundle ZIP, export manifest, Sigstore backend, local capsule
directory, ``--check-redaction``) honours only some options. An option it cannot honour used to be dropped
without a word, so the run could print VALID or PASSED with a check the operator asked
for never having run. Such a flag now exits 2 and names itself; nothing is verified.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from export_blob.helpers import make_capsule
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.signing import generate_keypair
from novafabric.export_blob.models import MANIFEST_FILENAME
from seal.test_verify_evidence_bundle import _make_bundle

runner = CliRunner()


@pytest.fixture
def keys(tmp_path: Path) -> tuple[Path, Path]:
    return generate_keypair(tmp_path / "keys")


@pytest.fixture
def manifest(tmp_path: Path, keys: tuple[Path, Path]) -> Path:
    priv, _pub = keys
    capsule = make_capsule(tmp_path / "caps", "run-a")
    dest = tmp_path / "out"
    exported = runner.invoke(
        app, ["export-blob", "--dest", str(dest), "-c", str(capsule), "--key", str(priv)]
    )
    assert exported.exit_code == 0, exported.output
    return dest / MANIFEST_FILENAME


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    return _make_bundle(tmp_path / "bundle.zip", {"run-capsule/outputs/stdout.txt": b"hi"})


@pytest.fixture
def capsule_dir(tmp_path: Path) -> Path:
    return make_capsule(tmp_path / "capsules", "run-b")


def _file(tmp_path: Path, name: str) -> str:
    path = tmp_path / name
    path.write_bytes(b"x")
    return str(path)


def _assert_refused(result, flag: str) -> None:  # type: ignore[no-untyped-def]
    assert result.exit_code == 2, result.output
    assert flag in result.output, result.output
    assert "VALID" not in result.output
    assert "PASSED" not in result.output


@pytest.mark.parametrize(
    ("extra", "flag"),
    [
        (["--capsule-id", "cap-1"], "--capsule-id"),
        (["--home", "/tmp/nova-home"], "--home"),
        (["--dest", "/tmp/elsewhere"], "--dest"),
    ],
)
def test_a_bundle_refuses_a_flag_it_cannot_honour(
    bundle: Path, tmp_path: Path, keys: tuple[Path, Path], extra: list[str], flag: str
) -> None:
    _priv, pub = keys
    result = runner.invoke(app, ["verify", str(bundle), "--public-key", str(pub), *extra])

    _assert_refused(result, flag)


@pytest.mark.parametrize(
    ("extra", "flag"),
    [
        (["--ca-bundle", "ca.pem"], "--ca-bundle"),
        (["--tsa-ca-bundle", "tsa.pem"], "--tsa-ca-bundle"),
        (["--crl-dir", "crls"], "--crl-dir"),
        (["--seal-config", "novaseal.yaml"], "--seal-config"),
        (["--capsule-id", "cap-1"], "--capsule-id"),
        (["--home", "/tmp/nova-home"], "--home"),
        (["--backend", "sigstore"], "--backend"),
    ],
)
def test_an_export_manifest_refuses_a_trust_flag_it_cannot_honour(
    manifest: Path, tmp_path: Path, keys: tuple[Path, Path], extra: list[str], flag: str
) -> None:
    _priv, pub = keys
    values = [_file(tmp_path, v) if "." in v else v for v in extra]
    result = runner.invoke(
        app, ["verify", str(manifest), "--public-key", str(pub), *values]
    )

    _assert_refused(result, flag)


@pytest.mark.parametrize(
    ("extra", "flag"),
    [
        (["--ca-bundle", "ca.pem"], "--ca-bundle"),
        (["--public-key", "signer.pub"], "--public-key"),
        (["--dest", "/tmp/elsewhere"], "--dest"),
        (["--seal-config", "novaseal.yaml"], "--seal-config"),
    ],
)
def test_the_sigstore_backend_refuses_a_flag_it_cannot_honour(
    capsule_dir: Path, tmp_path: Path, extra: list[str], flag: str
) -> None:
    values = [_file(tmp_path, v) if "." in v else v for v in extra]
    result = runner.invoke(
        app, ["verify", str(capsule_dir), "--backend", "sigstore", *values]
    )

    _assert_refused(result, flag)


@pytest.mark.parametrize(
    ("extra", "flag"),
    [
        (["--public-key", "signer.pub"], "--public-key"),
        (["--dest", "/tmp/elsewhere"], "--dest"),
        (["--capsule-id", "cap-1"], "--capsule-id"),
        (["--home", "/tmp/nova-home"], "--home"),
    ],
)
def test_a_capsule_directory_refuses_a_flag_it_cannot_honour(
    capsule_dir: Path, tmp_path: Path, extra: list[str], flag: str
) -> None:
    values = [_file(tmp_path, v) if "." in v else v for v in extra]
    result = runner.invoke(app, ["verify", str(capsule_dir), *values])

    _assert_refused(result, flag)


@pytest.mark.parametrize(
    ("extra", "flag"),
    [
        (["--public-key", "signer.pub"], "--public-key"),
        (["--tsa-ca-bundle", "tsa.pem"], "--tsa-ca-bundle"),
        (["--seal-config", "novaseal.yaml"], "--seal-config"),
        (["--ledger-pubkey", "ledger.pub"], "--ledger-pubkey"),
        (["--dest", "/tmp/elsewhere"], "--dest"),
        (["--capsule-id", "cap-1"], "--capsule-id"),
        (["--home", "/tmp/nova-home"], "--home"),
        (["--backend", "sigstore"], "--backend"),
        # CRLs check the signer chain, which only --ca-bundle asks for.
        (["--crl-dir", "crls"], "--crl-dir"),
        (["--crl-strict"], "--crl-strict"),
    ],
)
def test_check_redaction_refuses_a_flag_it_cannot_honour(
    tmp_path: Path, extra: list[str], flag: str
) -> None:
    values = [_file(tmp_path, v) if "." in v else v for v in extra]
    seal = _file(tmp_path, "proof.seal.json")
    report = _file(tmp_path, "proof.json")
    result = runner.invoke(app, ["verify", report, "--check-redaction", seal, *values])

    _assert_refused(result, flag)
    assert "does not apply to --check-redaction" in result.output, result.output


def test_check_redaction_takes_crl_flags_with_a_ca_bundle(tmp_path: Path) -> None:
    seal = _file(tmp_path, "proof.seal.json")
    report = _file(tmp_path, "proof.json")
    result = runner.invoke(
        app,
        [
            "verify", report, "--check-redaction", seal,
            "--ca-bundle", _file(tmp_path, "ca.pem"),
            "--crl-dir", "crls", "--crl-strict",
        ],
    )

    # The check runs and judges the seal (which is junk here), instead of refusing.
    assert result.exit_code == 1, result.output
    assert "does not apply" not in result.output, result.output
