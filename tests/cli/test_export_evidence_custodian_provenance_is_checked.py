"""`nova export-evidence --custodian-provenance` rejects an unknown value cleanly.

Bug: the option was a free string passed to the ``Custodian`` model with a
``type: ignore``. ``--with-custody --custodian a@b --custodian-provenance oidcc``
loaded the signing key, then ended in a pydantic ``ValidationError`` traceback.
"""

from __future__ import annotations

import typing
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from novafabric.cli import export_evidence as mod
from novafabric.cli.main import app
from novafabric.evidence.admissibility import Custodian

runner = CliRunner()


@pytest.fixture
def paths(tmp_path: Path) -> tuple[Path, Path, Path]:
    key = tmp_path / "signing_key.pem"
    key.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    return capsule, key, tmp_path / "bundle.zip"


def _args(capsule: Path, key: Path, out: Path, provenance: str) -> list[str]:
    return [
        "export-evidence", str(capsule), "--key", str(key), "--output", str(out),
        "--with-custody", "--custodian", "custodian@example.com",
        "--custodian-provenance", provenance,
    ]


def test_the_accepted_values_are_the_models_literal() -> None:
    annotation = Custodian.model_fields["provenance"].annotation
    assert set(mod.CUSTODIAN_PROVENANCES) == set(typing.get_args(annotation))


def test_an_unknown_provenance_is_a_usage_error_not_a_traceback(
    paths: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, key, out = paths

    def _no_build(*_args: object, **_kwargs: object) -> Path:
        raise AssertionError("the bundle must not be built")

    monkeypatch.setattr(mod.EvidenceBundleBuilder, "build", _no_build)

    result = runner.invoke(app, _args(capsule, key, out, "oidcc"))

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "--custodian-provenance" in result.output
    assert "oidcc" in result.output
    assert not out.exists()


@pytest.mark.parametrize("provenance", ["novaseal-identity", "oidc", "operator_declared"])
def test_every_documented_value_reaches_the_builder(
    paths: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch, provenance: str
) -> None:
    capsule, key, out = paths
    seen: dict[str, object] = {}
    real_init = mod.EvidenceBundleBuilder.__init__

    def _spy_init(self: object, *args: object, **kwargs: object) -> None:
        seen["custodian"] = kwargs.get("custodian")
        real_init(self, *args, **kwargs)  # type: ignore[arg-type]

    def _stop(*_args: object, **_kwargs: object) -> Path:
        raise mod.CapsuleValidationError("stopped by the test after the builder was made")

    monkeypatch.setattr(mod.EvidenceBundleBuilder, "__init__", _spy_init)
    monkeypatch.setattr(mod.EvidenceBundleBuilder, "build", _stop)

    result = runner.invoke(app, _args(capsule, key, out, provenance))

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    custodian = seen["custodian"]
    assert isinstance(custodian, Custodian)
    assert custodian.provenance == provenance
